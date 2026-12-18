"""LLM provider that shells out to the locally installed ``claude`` CLI in
headless mode, authenticated through the user's **Claude Code subscription
login** (``claude login``) — no API key.

Verified against ``claude --version`` 2.1.276 on this machine (2026-09-19):
``claude -p --output-format stream-json --verbose --model <alias> ...``
prints one JSON object per line on stdout — the ``system``/``assistant``/
``user`` events of the turn and a final ``result`` event (``result``,
``usage``, ``total_cost_usd``, ``is_error``, ``stop_reason``,
``session_id``, ``num_turns``, ``modelUsage``, ...); diagnostic/log lines
(e.g. an "unrecognized model" notice) go to stderr, never stdout, so every
stdout line is a JSON document.

**Streaming JSON is used for every role** (COM-229), not only the coder:
it is the only mode that reports what the model *called* on the way to its
answer. The stream's ``tool_use``/``tool_result`` blocks are compressed to
one ``{name, purpose, result}`` entry per call and returned on
:attr:`~src.providers.base.LLMResponse.tool_trace`, which the gateway puts
on the attempt's run-log line beside ``usage`` (COM-228). A stream that
reports no tool call and no usage still produces a recorded attempt — the
fields are then empty/zero, never missing. The mode is a detail of this
provider: roles ask the gateway for a run and know nothing about it.

Command line built by :meth:`ClaudeCodeProvider.complete`::

    claude -p
           --output-format stream-json
           --verbose
           --model <model>
           (--tools "" --strict-mcp-config
            | --mcp-config <json> --allowed-tools <allowlist>
              --strict-mcp-config)
           (--no-session-persistence            # default: stateless call
            | <nothing>                          # open session, first turn
            | --resume <session_id>              # open session, follow-up turn
            | --resume <session_id> --fork-session)  # non-mutating session fork
           --setting-sources ""
           --permission-prompts none
           --system-prompt <flattened system text>
           [extra_args...]

An **agent role launch** (``role=`` given, or an explicit ``mcp_access=``)
gets spec-editor's own MCP server instead of ``--tools ""``, so the role can
read the requirements model rather than guess from the text context alone
(COM-152). The config and its read-only allowlist come from
:mod:`src.providers.mcp_access` — one builder for every role, so the tool
set can't drift between analyst, managers, judge and coder. When neither
the HTTP endpoint nor stdio answers, the role still launches (with
``--tools ""``) and ``model access unavailable`` goes to the run log.

The **coder role** is launched the same way — same ``--mcp-config``, same
read-only model allowlist, plus the CLI's code tools
(:data:`~src.providers.mcp_access.CODER_CODE_TOOLS`) — and never with
``--strict-mcp-config`` and no ``--mcp-config`` beside it (COM-155). What
its task points at, and what happens when one of those element ids can't
be read, lives in :mod:`src.providers.coder_task`.

Flag rationale (goal: a deterministic completion with no state left
behind; for a plain, role-less call also a pure single-turn one with no
tool calling at all):

- ``-p`` / ``--print``: non-interactive, print-and-exit.
- ``--output-format stream-json`` (+ ``--verbose``, which the CLI requires
  with ``-p`` to emit the events rather than only the result): structured
  result + usage + cost *and* the tool calls of the turn, instead of
  scraping plain text or seeing only the final object (COM-229).
- ``--model <model>``: accepts either a latest-model alias (``sonnet``,
  ``opus``, ``fable``, ``haiku``) or a full model id — both forms are
  passed through as given.
- ``--tools ""`` (no MCP access): disables every built-in tool
  (Bash/Read/Edit/WebFetch/...). This is *also* what makes the call
  single-turn without needing ``--max-turns``: with no tool available to
  call, the model always produces one text turn and stops (``num_turns:
  1`` in every call made while building this provider) — this CLI
  version's ``--help`` doesn't even list a ``--max-turns`` flag, so we
  don't pass one.
- ``--mcp-config <json> --allowed-tools <allowlist>`` (agent role launch):
  the built-in tools stay off, and the only tools the role can reach are
  spec-editor's own read-only ones
  (:data:`~src.providers.mcp_access.READ_ONLY_TOOLS`, passed as the CLI's
  ``mcp__spec-editor__<tool>`` names). Such a call is deliberately
  multi-turn: the model reads the model, then answers.
- ``--no-session-persistence``: nothing is written to ``~/.claude/`` for
  this call; it cannot be ``--resume``d. This is every call's default.
  A caller that wants a follow-up turn in the same conversation instead of
  a fresh call carrying the whole prompt again (the analyst answering the
  validator's violations, SRC-068 item 1) opens a session first
  (:meth:`ClaudeCodeProvider.open_session`): its calls then run without
  the flag, in one working directory kept for the session, the
  ``session_id`` of the stream's ``result`` event becomes
  :attr:`ClaudeCodeProvider.session_id`, and a call after
  :meth:`ClaudeCodeProvider.resume_session` is launched as
  ``--resume <session_id>`` with only the new turn on stdin and the
  session's own system prompt passed again. Verified live against
  ``claude`` 2.1.276 (2026-09-29): the resumed call answers from the
  earlier turn and reports the same ``session_id``.
- ``--strict-mcp-config``: use *only* the ``--mcp-config`` given here — no
  user/project MCP tool augmentation leaks in. With no ``--mcp-config``
  (a plain, role-less call) it yields zero MCP servers — which is why it
  is *not* passed for a coder launch that found no transport: there,
  zero MCP servers is the accident, not the goal (COM-155).
- ``--setting-sources ""``: ignore user/project/local ``settings.json``
  (hooks, permission rules, model aliases, ...) for a clean, reproducible
  environment. Verified live that this does *not* affect authentication —
  the subscription login is a separate credential store, not a settings
  source.
- ``--permission-prompts none``: belt-and-suspenders — anything that would
  otherwise prompt for permission is auto-denied instead of hanging (should
  be unreachable with ``--tools ""``, but costs nothing to set).
- ``--system-prompt <text>`` (always passed, even as ``""``): replaces the
  CLI's own default system prompt outright, rather than
  ``--append-system-prompt``, which would keep Claude Code's default
  persona/tooling/environment text *underneath* ours. That default prompt
  talks about tool access, the working directory, git status etc. — all
  misleading here since the built-in tools are disabled and ``cwd`` is a
  throwaway empty temp dir. ``--system-prompt`` is used whenever there is a
  ``SYSTEM`` message (its content) and even when there is none (as
  ``""``), so behaviour never depends on the CLI's own default persona.
  Its text is assembled against the resolved MCP access
  (:func:`~src.providers.mcp_access.system_prompt_for_access`): a launch
  that gets no ``--mcp-config`` also gets no prompt block naming the
  model's tools — the "model is not reachable" note goes out instead,
  and the call log records ``mcp_available`` (COM-163).
- ``cwd`` = a fresh, empty ``tempfile.TemporaryDirectory`` for the call:
  guarantees no project ``CLAUDE.md`` (or anything else) is auto-discovered.
- ``env``: built by
  :func:`~src.providers.account.build_child_env` — only the variables of
  the documented allow-list (:data:`~src.providers.account.CHILD_ENV_KEYS`:
  ``PATH``, the host OS's login variables ``HOME``/``USER``/``LOGNAME`` and
  ``XDG_*`` on Linux, the project key, the engine address, the config
  directories), never the parent's whole environment, and then the pool
  ``account=``'s own variables on top. The inherited *login and session*
  keys (:data:`~src.providers.account.INHERITED_LOGIN_ENV`) are not on the
  list, so the nested ``claude`` never runs on an enclosing session's login;
  ``USER`` is, because without it the macOS Keychain login is not found and
  the CLI answers ``Not logged in`` (COM-184, COM-1370).

An **account of the model pool** (``account=``, an
:class:`~src.providers.account.AccountIsolation`) launches the CLI
against that account's own configuration directory instead of the ambient
login: ``CLAUDE_CONFIG_DIR`` — and ``HOME`` when the account has its own —
are set for this call only, so two pool accounts never share a login or see
each other's session (COM-121). The account's directory is validated by
the provider-selection plugin's account pool before the account is ever
handed a task; what reaches here is a directory already known to exist.
With no account (no plugin) the CLI runs on the one login it finds itself.
Only ``account_id`` is logged, never the directory (REQ-024).

The MCP tools an agent role gets are called by the CLI's *own* MCP client —
a fundamentally different mechanism from the OpenAI-style function calling
:class:`~src.providers.base.ToolDef` list this provider's ``tools=``
parameter is shaped for. So ``tools`` is still ignored and
:meth:`supports_tools` still returns ``False``: a caller cannot hand this
provider a tool list and get tool calls back in the response.

How long a call may take is not a constant of this module: it is resolved
per call by :mod:`src.providers.role_timeout` from the role's class and the
machine's load average, and the whole computation (effective timeout, role
class, base, load average, cores, coefficient) goes into this provider's
call log — on the timeout path too, where the raised
:class:`~src.providers.role_timeout.RoleCallTimeoutError` quotes the same
effective timeout (COM-167, COM-168).

Privacy: the prompt/system text sent to the CLI and the ``result`` text it
returns are never logged or journalled here — only token counts, cost, and
call metadata (mirrors every other provider in this package).








"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.extensions.registry import get_extension
from src.providers.account import (
    AccountIsolation,
    build_child_env,
    make_run_home,
    remove_run_home,
)
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolDef,
)
from src.providers.errors import (
    ProviderError,
    ProviderErrorCode,
    classify_status,
    run_with_retry,
)
from src.providers.mcp_access import (
    MCP_SERVER_NAME,
    McpAccess,
    McpUnreachableError,
    build_coder_system_prompt,
    emit_mcp_access_resolved,
    emit_mcp_connect_failure,
    is_coder_role,
    is_reengineer_role,
    is_single_turn_role,
    system_prompt_for_access,
)
from src.providers.role_timeout import (
    RoleCallTimeout,
    RoleCallTimeoutError,
    RoleTimeoutConfig,
    compute_role_timeout,
    load_role_timeout_config,
    record_effective_timeout,
)
from src.providers.text_stream import text_observer
from src.tracing import implements, implements_module

implements_module(
    "COM-121", "COM-152", "COM-155", "COM-167", "COM-168", "COM-229", "COM-258"
)


logger = get_logger(__name__)

_DEFAULT_BINARY = "claude"
_STDERR_TAIL_CHARS = 2000
#: A tool call's logged ``purpose`` is a summary, not its whole input.
_MAX_PURPOSE_CHARS = 200

#: The provider key of this provider in ``llm.models`` — what a
#: ``provider_limited`` result names as the provider that refused.
PROVIDER_KEY = "claude-code"


def claude_code_supports_effort(binary: str = _DEFAULT_BINARY) -> bool:
    """Whether the installed CLI documents an ``--effort`` flag (COM-060).

    Never raises: a CLI whose ``--help`` cannot be read counts as unsupported.
    """
    path = shutil.which(binary)
    if not path:
        return False
    try:
        result = subprocess.run(
            [path, "--help"], capture_output=True, text=True, timeout=10
        )
    except Exception:
        return False
    return "--effort" in (result.stdout or "")


def claude_code_available(binary: str = _DEFAULT_BINARY) -> tuple[bool, str]:
    """Best-effort check: is ``binary`` on PATH and does ``--version`` run?

    Returns ``(available, detail)`` — ``detail`` is the version string on
    success, or a short human-readable reason on failure. Never raises
    (used from synchronous CLI code — ``init`` — as well as logged
    best-effort from the async factory path; a broken check must never
    itself crash the caller).
    """
    path = shutil.which(binary)
    if not path:
        return False, f"'{binary}' not found on PATH"
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:
        return False, f"'{binary} --version' failed: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:200]
        return False, f"'{binary} --version' exited {result.returncode}: {detail}"
    return True, (result.stdout or result.stderr or "").strip()


@implements("REQ-084", note="): older messages are not replayed.")
def _flatten_messages(messages: list[Message]) -> tuple[str, str]:
    """Split ``messages`` into ``(system_text, prompt_text)`` for the CLI.

    ``system_text`` is every SYSTEM message's content, joined with a blank
    line (goes to ``--system-prompt``). Every other message becomes one
    ``"User: ..."``/``"Assistant: ..."`` block, in original order, joined
    with a blank line — the transcript's last message is whatever the
    caller's own message list ends with (normally the latest USER turn).
    When the list carries an observation block, the transcript starts at
    the block (
    """
    system_parts = [
        m.content for m in messages if m.role == MessageRole.SYSTEM and m.content
    ]
    system_text = "\n\n".join(system_parts)

    from src.agents.compaction import OBSERVATION_BLOCK  # circular at module level

    # A new session starts from the task's observation block: whatever was
    # observed before it is already in the block, so it is not replayed.
    block_idx = next(
        (i for i, m in enumerate(messages) if m.name == OBSERVATION_BLOCK), 0
    )
    blocks: list[str] = []
    for i, m in enumerate(messages):
        if m.role == MessageRole.SYSTEM or i < block_idx:
            continue
        label = "Assistant" if m.role == MessageRole.ASSISTANT else "User"
        blocks.append(f"{label}: {m.content or ''}")

    return system_text, "\n\n".join(blocks)


@implements("COM-229")
def _parse_cli_stream(stdout_text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse the CLI's ``--output-format stream-json`` stdout (COM-229).

    Returns ``(result_event, tool_calls)``: the stream's final ``result``
    event — the same object ``--output-format json`` used to print, so the
    ``result``/``usage``/``total_cost_usd``/``is_error`` handling downstream
    is unchanged — and the turn's tool calls, compressed to one
    ``{name, purpose, result}`` entry each, in call order.

    A line that is not JSON is skipped rather than raised on: a stray
    stdout line must not lose the whole turn. Raises
    :class:`json.JSONDecodeError` only when *no* result event arrived at
    all, which is the same failure the caller already answers for.


    """
    result: dict[str, Any] | None = None
    calls: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    for line in stdout_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result":
            result = event
            continue
        for block in _content_blocks(event):
            if block.get("type") == "tool_use":
                server, name = _split_mcp_tool_name(str(block.get("name") or ""))
                call = {
                    "name": name,
                    "server": server,
                    "element_id": _tool_element_id(block.get("input")),
                    "purpose": _tool_purpose(block.get("input")),
                    "result": None,
                }
                if path := _tool_path(block.get("input")):
                    call["path"] = path
                calls.append(call)
                use_id = str(block.get("id") or "")
                if use_id:
                    by_id[use_id] = call
            elif block.get("type") == "tool_result":
                found = by_id.get(str(block.get("tool_use_id") or ""))
                if found is not None:
                    found["result"] = "error" if block.get("is_error") else "ok"
                    found["output"] = block.get("content", "")

    if result is None:
        raise json.JSONDecodeError("no result event in stream", stdout_text, 0)
    return result, calls


@implements("COM-2810.report_unreachable_mcp", silent=True)
def _mcp_connection_refused(stdout_text: str) -> bool:
    """True when the turn never reached the project's MCP server.


    The CLI reports the server as ``failed`` at start, or a call of its tools
    was refused the connection; either counts only when no call of its tools
    succeeded.
    """
    ours: set[str] = set()
    refused = False
    for line in stdout_text.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            refused = refused or any(
                isinstance(server, dict)
                and server.get("name") == MCP_SERVER_NAME
                and server.get("status") == "failed"
                for server in event.get("mcp_servers") or []
            )
        for block in _content_blocks(event):
            if block.get("type") == "tool_use":
                server, _ = _split_mcp_tool_name(str(block.get("name") or ""))
                if server == MCP_SERVER_NAME:
                    ours.add(str(block.get("id") or ""))
            elif (
                block.get("type") == "tool_result"
                and str(block.get("tool_use_id") or "") in ours
            ):
                if not block.get("is_error"):
                    return False
                refused = refused or "ECONNREFUSED" in str(block.get("content"))
    return refused


def _split_mcp_tool_name(raw: str) -> tuple[str | None, str]:
    """``mcp__<server>__<tool>`` -> ``(server, tool)``; any other name -> ``(None, name)``."""
    if raw.startswith("mcp__"):
        server, sep, tool = raw[len("mcp__") :].partition("__")
        if sep and tool:
            return server, tool
    return None, raw


def _tool_element_id(tool_input: Any) -> str | None:
    """The ``element_id`` argument of a tool call, when it has one."""
    if isinstance(tool_input, dict):
        value = tool_input.get("element_id")
        if isinstance(value, str) and value:
            return value
    return None


def _content_blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    """The content blocks of an ``assistant``/``user`` stream event."""
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _tool_path(tool_input: Any) -> str | None:
    """The path argument of a tool call, bounded, when it has one."""
    if isinstance(tool_input, dict):
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                return value[:_MAX_PURPOSE_CHARS]
    return None


def _tool_purpose(tool_input: Any) -> str | None:
    """What a tool call was for, bounded — never a copy of its arguments."""
    if tool_input is None:
        return None
    if isinstance(tool_input, dict):
        for key in ("description", "file_path", "command", "pattern", "path", "query"):
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                return value[:_MAX_PURPOSE_CHARS]
    text = json.dumps(tool_input, ensure_ascii=False, default=str)
    return text[:_MAX_PURPOSE_CHARS] or None


_MISSING_STDIN_MARKERS = (
    "no stdin data received",
    "input must be provided either through stdin",
)


def _to_status(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_missing_stdin(stderr: str) -> bool:
    low = stderr.lower()
    return any(m in low for m in _MISSING_STDIN_MARKERS)


@implements("COM-1391", "REQ-228")
class ProviderTransportError(ProviderError):
    """The CLI never got its prompt (a transport failure).



    Code ``TRANSPORT``: the model was never reached, so the policy table
    retries it.
    """

    def __init__(self, provider: str, detail: str) -> None:
        super().__init__(
            ProviderErrorCode.TRANSPORT, detail, provider=provider, detail=detail
        )


@implements("COM-862")
class ProviderNotStartedError(RuntimeError):
    """The provider's program is missing or cannot be started.


    An environment fault, not a result of the task: callers retry the same
    task after a pause instead of failing it or spending an attempt.
    """

    def __init__(self, provider: str, detail: str) -> None:
        super().__init__(detail)
        self.provider = provider
        self.detail = detail


class ClaudeCodeProvider(LLMProvider):
    """LLM provider via the local Claude Code CLI, using the user's
    Claude Code subscription login instead of an API key.

    ``role`` (non-empty) marks the call as an **agent role launch**: the
    CLI is given spec-editor's MCP server and the shared read-only
    allowlist instead of ``--tools ""`` (COM-152). ``mcp_access=`` skips
    the transport resolution and uses the given
    :class:`~src.providers.mcp_access.McpAccess` as-is.

    ``project_path`` is the current project and every factory that builds
    a role provider must pass it (COM-162): it is what the stdio
    transport is launched against and what the ``mcp/access_resolved``
    event is journalled into. A role provider built without it resolves
    against the process's working directory instead of the project.

    ``account`` is the pool account this provider calls as (COM-121). Given
    one, the CLI runs against that account's own configuration directory
    instead of the ambient login; without one, it runs as whoever
    ``claude login`` left logged in on this machine.

    No function-call tool calling (:meth:`supports_tools` is ``False`` —
    ``tools=`` is always ignored). ``temperature``/``max_tokens`` have no
    CLI equivalent and are silently ignored too — the CLI's own
    model/effort settings are the only levers available.
    """

    def __init__(
        self,
        model: str = "sonnet",
        *,
        binary: str = _DEFAULT_BINARY,
        timeout_s: int | None = None,
        timeout_config: RoleTimeoutConfig | None = None,
        extra_args: list[str] | None = None,
        role: str = "",
        project_path: str | Path | None = None,
        mcp_access: McpAccess | None = None,
        account: AccountIsolation | None = None,
        effort: str = "",
    ) -> None:
        self._model = model
        self._effort = effort
        self._applied_effort = ""
        self._binary = binary
        # No fixed timeout: each call computes its own from the role class
        # and the machine's load (COM-167). ``timeout_s`` is an explicit
        # per-call override that skips the load correction.
        self._timeout_override_s = timeout_s
        self._timeout_config = timeout_config or load_role_timeout_config(project_path)
        self._extra_args = list(extra_args) if extra_args else []
        self._role = role
        self._project_path = project_path
        self._mcp_access = mcp_access
        self._mcp_access_injected = mcp_access is not None
        self._mcp_access_context: tuple[str, str, str] | None = None
        self._account = account
        self._account_unusable = False
        # One mcp/access_resolved event per provider, not per call (COM-162).
        self._mcp_access_recorded = False
        self._mcp_failure_context: tuple[str, str, str] | None = None
        # Session continuation (see open_session): all empty while no session
        # is open, which keeps every call a stateless --no-session-persistence one.
        self._session_dir: str | None = None
        self._session_id = ""
        self._session_system_text = ""
        self._resumed_session_id = ""
        self._fork_session = False

    # ── Session continuation (SRC-068 item 1) ──

    def open_session(self) -> bool:
        """Keep this provider's calls resumable from now on.

        Later calls run without ``--no-session-persistence``, in one working
        directory kept for the session (the CLI files a session under the
        directory it ran in), and each one's ``session_id`` becomes
        :attr:`session_id`. Always ``True``: the CLI can resume.
        """
        if self._session_dir is None:
            self._session_dir = tempfile.mkdtemp(
                prefix="spec-editor-claude-code-session-"
            )
        return True

    @property
    def session_id(self) -> str:
        """The session the last call left while a session is open, ``""``
        otherwise — also after a call that failed, so a failed turn is
        never resumed."""
        return self._session_id

    @implements("COM-533")
    def resume_session(self, session_id: str) -> None:
        """Make the next call ``--resume <session_id>``: its messages are only
        the new turn; without a system message of its own it is sent with
        the system prompt the session was opened with.


        """
        self.open_session()
        self._resumed_session_id = session_id
        self._fork_session = False

    @implements("COM-3123", "COM-3123.fork_provider_session")
    def fork_provider_session(self, session_id: str) -> bool:
        """Make the next call a non-mutating fork of ``session_id``
        (``--resume <session_id> --fork-session``).

        Returns ``True`` when armed with a non-empty ``session_id``, ``False``
        otherwise. The CLI creates a new session ID for the forked turn so
        parallel callers share the prefix without mutating the source session
        or sibling forks.
        """
        if not session_id or not session_id.strip():
            return False
        self.open_session()
        self._resumed_session_id = session_id
        self._fork_session = True
        return True

    def close_session(self) -> None:
        """Forget the session and remove its working directory; calls are
        stateless again. The transcript the CLI wrote stays in the account's
        own configuration directory, under the CLI's own retention."""
        self._session_id = ""
        self._session_system_text = ""
        self._resumed_session_id = ""
        self._fork_session = False
        if self._session_dir is not None:
            shutil.rmtree(self._session_dir, ignore_errors=True)
            self._session_dir = None

    @implements("COM-533", "COM-3123", "COM-3123.fork_provider_session")
    def _session_args(
        self, resumed_session_id: str, *, fork: bool = False
    ) -> list[str]:
        """The session block of one call's command line (see the module
        docstring): stateless, the first turn of an open session, a
        follow-up turn of it, or a non-mutating fork of an existing session.


        """
        if resumed_session_id:
            if fork:
                return ["--resume", resumed_session_id, "--fork-session"]
            return ["--resume", resumed_session_id]
        if self._session_dir is not None:
            return []
        return ["--no-session-persistence"]

    @property
    def account_id(self) -> str:
        """The pool account this provider calls as, ``""`` when it has none."""
        return self._account.account_id if self._account is not None else ""

    @implements("COM-121", "COM-184", "COM-1370")
    def call_env(self) -> dict[str, str]:
        """The environment one CLI call is launched with (COM-121, COM-184).

        Built by :func:`~src.providers.account.build_child_env`, the
        one place that builds it for every launch path: only the allow-listed
        variables (the host OS's login ones included), never the parent's
        whole environment, and this provider's account on top — which is
        what makes two pool accounts two separate logins rather than two
        names for the one the machine happens to be logged into.




        """
        return build_child_env(self._account)

    @property
    def account_usable(self) -> bool:
        """``False`` once the login probe found this provider's account not
        logged in (COM-297)."""
        return not self._account_unusable

    @implements("COM-297", "COM-1370")
    async def verify_account_identity(self) -> bool:
        """Probe one cheapest CLI call under exactly :meth:`call_env`.

        Run at provider start and at every account switch (a switch builds a
        provider for the new account). On ``Not logged in`` journals
        ``provider/login-failed`` with ``account_id`` and ``env_keys`` and marks
        the account unusable; returns whether the login answered.



        """
        env = self.call_env()
        with tempfile.TemporaryDirectory(prefix="spec-editor-claude-login-") as cwd:
            rc, stdout, stderr = await self._run_cli(
                [
                    self._binary,
                    "-p",
                    "--no-session-persistence",
                    "--tools",
                    "",
                    "--model",
                    self._model,
                    "--setting-sources",
                    "",
                ],
                "ok",
                cwd,
                env,
                self.resolve_call_timeout(),
                {"log": {}},
            )
        out = (stdout + stderr).decode("utf-8", errors="replace").lower()
        if rc == 0 or "not logged in" not in out:
            return True
        self._account_unusable = True
        from src.tracing import emit_op_event

        emit_op_event(
            "provider/login-failed",
            "error",
            "provider/login-failed",
            {"account_id": self.account_id, "env_keys": sorted(env)},
            project_path=self._project_path,
            element_id="COM-297",
            delivery=True,
            operation="provider/login-failed",
            outcome="error",
        )
        return False

    @implements("COM-167")
    def resolve_call_timeout(self) -> RoleCallTimeout:
        """The timeout of the call about to be launched (COM-167).

        Resolved per call, not per provider: the load average is read now,
        so a call launched on a loaded machine gets the longer timeout even
        when the provider was built while the machine was idle.

        Provider path of COM-167.compute_role_timeout.


        """
        return compute_role_timeout(
            self._role,
            config=self._timeout_config,
            override_s=self._timeout_override_s,
        )

    @implements("COM-088")
    def _raise_if_limited(self, detail: str, *, error_type: str = "") -> None:
        """Answer a failed call that was really a provider limit typed (COM-088).

        Run on every failure path of the CLI call, for whatever role the
        provider was built with: the subscription session running out is not
        this run's failure, and an analyst manager, a tester or a project
        manager must learn that from the same
        :class:`~provider_pipeline.limits.ProviderLimitedError` the coder does.
        A signal that is not a limit is left alone and the caller raises its
        own ``RuntimeError``.


        """
        get_extension("provider_selection").raise_for_provider_limit(
            PROVIDER_KEY,
            self._model,
            role=self._role,
            message=detail,
            error_type=error_type,
            # The limit names the account and the project it was hit in, so the
            # selection extension can take the account out of its failover order.
            account_id=self.account_id,
            project_path=self._project_path,
        )

    @property
    def model(self) -> str:
        """This provider's model id (for cost-estimation lookups etc.).

        Prefixed with ``claude-code/`` so a resolved
        :class:`~src.providers.profiles.ProfileProvider` route is
        distinguishable from a direct API model id in traces/logs. Cost
        estimation looks the pair up in the ``llm.models`` registry, which
        keys every record by ``"<provider>/<model>"`` as well as by its bare
        model id (see :meth:`src.providers.pricing.PriceTable.entry_for`).
        """
        return f"claude-code/{self._model}"

    @property
    def provider_key(self) -> str:
        """What the run log calls this provider (COM-228)."""
        return PROVIDER_KEY

    @staticmethod
    def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
        """Kill ``proc``'s whole process group (see the ``start_new_session``
        comment in :meth:`complete` for why this must not be a plain
        ``proc.kill()``)."""
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    def supports_tools(self) -> bool:
        """Always ``False`` — no OpenAI-style function calling.

        An agent role launch *does* get tools (spec-editor's read-only MCP
        allowlist), but they're called by the CLI's own MCP client and
        never surface as ``LLMResponse.tool_calls``. That's a different
        mechanism from the ``ToolDef`` list this provider's ``tools=``
        parameter is shaped for, so it isn't a way to make
        ``supports_tools()`` return ``True`` here.
        """
        return False

    @implements("COM-162", "COM-499", "COM-2267")
    def resolve_mcp_access(self) -> McpAccess | None:
        """MCP access for this provider's role, resolved once and cached.

        ``None`` for a plain (role-less) call — those keep ``--tools ""``.
        For an agent role, this is where the HTTP health check and the
        stdio fallback happen (see
        :func:`~src.providers.mcp_access.build_mcp_access`); the result is
        cached, including a ``transport="none"`` one, so a role's repeated
        calls don't re-probe a server that isn't there.

        The acceptance-criterion judge (``tester-judge`` and its aliases,
        :func:`~src.providers.mcp_access.is_single_turn_role`) is also
        ``None`` here, whatever ``role`` it was built with: it is a
        one-turn call over evidence the host already assembled, never an
        agent with its own MCP/tool access (COM-499).

        This is also the one point that records the outcome — exactly one
        ``mcp/access_resolved`` event per provider, emitted here rather
        than inside :func:`~src.providers.mcp_access.build_mcp_access` so
        that a reused provider (every further call of the same role run)
        doesn't emit a duplicate (COM-162).




        """
        if not self._role or is_single_turn_role(self._role):
            return self._mcp_access
        from src.providers.mcp_access import mcp_launch_context

        context = mcp_launch_context()
        if not self._mcp_access_injected and (
            self._mcp_access is None or self._mcp_access_context != context
        ):
            from src.providers.factory import grant_headless_role_access

            try:
                self._mcp_access = grant_headless_role_access(
                    self._project_path,  # type: ignore[arg-type]
                    self._role,
                )
            except McpUnreachableError as exc:
                if self._mcp_failure_context != context:
                    self._mcp_failure_context = context
                    emit_mcp_connect_failure(
                        exc, role=self._role, project_path=self._project_path
                    )
                raise
            self._mcp_access_context = context
            self._mcp_access_recorded = False
        if not self._mcp_access_recorded:
            self._mcp_access_recorded = True
            if self._mcp_access is not None:
                emit_mcp_access_resolved(
                    self._mcp_access,
                    role=self._role,
                    project_path=self._project_path,
                )
        return self._mcp_access

    def _tool_args(self) -> list[str]:
        """The tool/MCP block of the command line, ``--strict-mcp-config``
        included — it is only ever passed *together with* ``--mcp-config``.

        Three shapes:

        - agent role with MCP: ``--mcp-config``/``--allowed-tools`` (+
          strict), the role's whole tool surface, all three from
          :meth:`~src.providers.mcp_access.McpAccess.cli_args` (COM-152,
          COM-155);
        - plain role-less call: ``--tools ""`` (+ strict — with no config,
          strict is what leaves the call zero MCP servers);
        - agent role whose transport didn't answer: ``model access
          unavailable`` to the run log and no MCP, rather than a failed run
          (COM-152). The coder then keeps its code tools and gets no
          ``--strict-mcp-config`` either, since COM-155 rules out that flag
          without a ``--mcp-config`` to go with it.
        """
        access = self.resolve_mcp_access()
        if access is None:
            return ["--tools", "", "--strict-mcp-config"]
        if not access.available:
            logger.warning(
                "model_access_unavailable",
                role=self._role,
                model=self._model,
                detail=access.warning,
            )
            if is_coder_role(self._role):
                return []
            return ["--tools", "", "--strict-mcp-config"]
        return access.cli_args()

    @property
    @implements("COM-700")
    def effort_applied(self) -> bool:
        """Whether the last call's command included ``--effort``."""
        return bool(self._applied_effort)

    @property
    @implements("COM-700")
    def effort(self) -> str:
        """The last call's ``--effort`` value, empty when the flag was omitted.

        Captured when building the command, so journal reads neither probe
        the CLI again nor report a different capability than the call used.


        """
        return self._applied_effort

    @implements("COM-060")
    def _effort_args(self) -> list[str]:
        """``--effort <level>`` when the CLI supports it; otherwise the call
        still runs and a WARN records that the effort was not applied.


        """
        self._applied_effort = ""
        if not self._effort:
            return []
        if claude_code_supports_effort(self._binary):
            self._applied_effort = self._effort
            return ["--effort", self._applied_effort]
        logger.warning(
            "effort_not_supported",
            role=self._role,
            model=self._model,
            requested_effort=self._effort,
            effort_supported=False,
        )
        return []

    @implements(
        "COM-1389", "COM-1450", note="a token-only account needs no login files,"
    )
    async def _run_cli(
        self,
        args: list[str],
        prompt_text: str,
        cwd: Any,
        env: dict[str, str],
        call_timeout: Any,
        timeout_record: dict[str, Any],
    ) -> tuple[int | None, bytes, bytes]:
        """Spawn the CLI once and collect its output.


        The prompt never goes through the event loop: it is written to a
        temp file handed over as stdin, so the CLI reads it at start even
        when the loop is blocked. (A short prompt could be the --print
        argument; the file route is used for every length.)
        """

        # so its launch gets a throwaway HOME removed when the CLI exits.
        run_home: Path | None = None
        if (
            self._account is not None
            and self._account.token
            and self._account.home is None
        ):
            run_home = make_run_home()
            env = {**env, "HOME": str(run_home)}
        try:
            return await self._run_cli_in(
                args, prompt_text, cwd, env, call_timeout, timeout_record
            )
        finally:
            remove_run_home(run_home)

    async def _run_cli_in(
        self,
        args: list[str],
        prompt_text: str,
        cwd: Any,
        env: dict[str, str],
        call_timeout: Any,
        timeout_record: dict[str, Any],
    ) -> tuple[int | None, bytes, bytes]:
        with tempfile.TemporaryFile(
            prefix="spec-editor-prompt-", dir=cwd
        ) as stdin_file:
            stdin_file.write(prompt_text.encode("utf-8"))
            stdin_file.flush()
            stdin_file.seek(0)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=stdin_file,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=cwd,
                    env=env,
                    # New session/process group so a timeout kills the whole
                    # tree (os.killpg), not just the direct child.
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                raise ProviderNotStartedError(
                    "claude-code",
                    f"claude-code: '{self._binary}' not found on PATH. "
                    f"Install Claude Code and run `claude login`, or "
                    f"choose a different LLM provider.",
                ) from exc
            except OSError as exc:
                raise ProviderNotStartedError(
                    "claude-code",
                    f"claude-code: '{self._binary}' could not be started: {exc}",
                ) from exc
            try:
                from src.providers.text_stream import emit_text, text_observer

                async def communicate_stream():
                    async def read_stdout():
                        chunks = []
                        while line := await proc.stdout.readline():
                            chunks.append(line)
                            try:
                                event = json.loads(line)
                            except (ValueError, UnicodeDecodeError):
                                continue
                            if event.get("type") == "stream_event":
                                delta = event.get("event", {}).get("delta", {})
                                if delta.get("type") == "text_delta":
                                    emit_text(delta.get("text", ""))
                        return b"".join(chunks)

                    stdout, stderr = await asyncio.gather(
                        read_stdout(), proc.stderr.read()
                    )
                    await proc.wait()
                    return stdout, stderr

                stdout, stderr = await asyncio.wait_for(
                    communicate_stream()
                    if text_observer.get() is not None
                    else proc.communicate(),
                    timeout=call_timeout.effective_timeout_s,
                )
            except asyncio.CancelledError:
                self._kill_process_group(proc)
                await proc.wait()
                raise
            except TimeoutError:
                self._kill_process_group(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except TimeoutError:
                    pass  # best-effort reap — never let a stuck kill hang the caller
                logger.warning(
                    "claude_code_call_timed_out",
                    model=self._model,
                    role=self._role,
                    **timeout_record["log"],
                )
                raise RoleCallTimeoutError(
                    call_timeout,
                    detail=f"model={self._model!r} — killed the process.",
                ) from None
        return proc.returncode, stdout, stderr

    @implements("REQ-228", "REQ-229")
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Run the call, retried per the claude-code policy table (REQ-228).

        A spent quota or a rate limit that outlasted its retries parks the
        account until its reset (REQ-229); an AUTH error is raised at once for
        the caller's account switch. Neither is retried.



        """
        calls = 0

        async def attempt() -> LLMResponse:
            nonlocal calls
            calls += 1
            return await self._complete_once(messages, tools, temperature, max_tokens)

        try:
            if self._resumed_session_id:
                # SRC-068: a resumed turn is not retried. Its one call spends the
                # resume request, so a retry would be a fresh call holding only
                # the new turn, without the history it continues.
                response = await attempt()
            else:
                response = await run_with_retry(
                    PROVIDER_KEY,
                    attempt,
                    account=self.account_id,
                    model=self._model,
                    role=self._role,
                )
        except ProviderError as err:
            if err.code in (ProviderErrorCode.RATE_LIMIT, ProviderErrorCode.QUOTA):
                self._raise_if_limited(str(err))
            raise
        response.transport_retry = calls - 1
        return response

    @implements(
        "COM-163",
        "COM-167",
        "COM-168",
        "COM-259",
        "REQ-084",
        "COM-2810.report_unreachable_mcp",
        note="the resumed session already holds the",
        silent=True,
    )
    async def _complete_once(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        """Run one headless ``claude -p`` call. See the module docstring
        for the exact command line and why each flag is there.

        ``tools`` is ignored (see :meth:`supports_tools`). ``temperature``/
        ``max_tokens`` are ignored — the CLI has no equivalent flag.

        The system prompt is assembled against this run's resolved MCP
        access: without it, the shared model-tool block is dropped and the
        "model is not reachable" note takes its place, so the CLI is never
        handed a prompt promising tools the launch doesn't pass (COM-163).

        The call's timeout is computed here, right before the launch, from
        the role class and the machine's current load (COM-167), and the
        whole computation goes to the call log (COM-168) — including on the
        timeout path, where the message quotes the timeout that was really
        applied.





        """
        access = self.resolve_mcp_access()
        mcp_available = access is not None and access.available
        call_timeout = self.resolve_call_timeout()
        # COM-168.record_effective_timeout: one value for the log, the task
        # record and the timeout message.
        timeout_record = record_effective_timeout(call_timeout)

        system_text, prompt_text = _flatten_messages(messages)
        # A follow-up turn is one call: the resume/fork request is spent here,
        # and the id is set again only by a call that succeeds (see session_id).
        resumed_session_id, self._resumed_session_id = self._resumed_session_id, ""
        fork_session, self._fork_session = self._fork_session, False
        self._session_id = ""
        if resumed_session_id:
            # history (and the block): only the new turn goes on stdin.
            turns = [m for m in messages if m.role != MessageRole.SYSTEM]
            prompt_text = _flatten_messages(turns[-1:])[1] if turns else ""
        if resumed_session_id and not system_text:
            system_text = self._session_system_text
        else:
            system_text = system_prompt_for_access(
                system_text, mcp_available=mcp_available
            )
            if is_coder_role(self._role):
                system_text = build_coder_system_prompt(system_text)
            if self._session_dir is not None and not resumed_session_id:
                self._session_system_text = system_text

        args = [
            self._binary,
            "-p",
            *self._effort_args(),
            # COM-229: streaming JSON for every role — the only mode that
            # reports the turn's tool calls, and `-p` needs --verbose to
            # print the events at all.
            "--output-format",
            "stream-json",
            "--verbose",
            *(
                ["--include-partial-messages"]
                if text_observer.get() is not None
                else []
            ),
            "--model",
            self._model,
            *self._tool_args(),
            *self._session_args(resumed_session_id, fork=fork_session),
            "--setting-sources",
            "",
            "--permission-prompts",
            "none",
            "--system-prompt",
            system_text,
            *self._extra_args,
        ]

        env = self.call_env()

        # An open session keeps one working directory for all of its turns;
        # a stateless call gets a throwaway one (see the module docstring).
        call_dir = (
            contextlib.nullcontext(self._session_dir)
            if self._session_dir is not None
            else tempfile.TemporaryDirectory(prefix="spec-editor-claude-code-")
        )
        with call_dir as cwd:
            returncode, stdout, stderr = await self._run_cli(
                args, prompt_text, cwd, env, call_timeout, timeout_record
            )
            stdout_text = stdout.decode("utf-8", errors="replace").strip()
            stderr_tail = stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL_CHARS:]
            if not stdout_text and _is_missing_stdin(stderr_tail):
                raise ProviderTransportError(
                    "claude-code",
                    f"claude-code: CLI exited {returncode} without stdin input. "
                    f"stderr: {stderr_tail or '(empty)'}",
                )

        if not stdout_text:
            detail = (
                f"claude-code: CLI exited {returncode} with no stdout. "
                f"stderr: {stderr_tail or '(empty)'}"
            )
            self._raise_if_limited(detail)
            raise ProviderError(
                ProviderErrorCode.EMPTY_RESPONSE, detail, provider=PROVIDER_KEY
            )

        try:
            data, tool_calls = _parse_cli_stream(stdout_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"claude-code: could not parse CLI JSON output "
                f"(exit={returncode}). stderr: {stderr_tail or '(empty)'}. "
                f"stdout (truncated): {stdout_text[:500]!r}"
            ) from exc

        if (
            mcp_available
            and access is not None
            and is_reengineer_role(self._role)
            and _mcp_connection_refused(stdout_text)
        ):
            refusal = McpUnreachableError(
                f"MCP server not reachable at {access.url}", url=access.url
            )
            emit_mcp_connect_failure(
                refusal, role=self._role, project_path=self._project_path
            )
            raise refusal

        if data.get("is_error") or returncode != 0:
            result_text = data.get("result") or "(no result text)"
            detail = (
                f"claude-code: CLI call failed (exit={returncode}, "
                f"stop_reason={data.get('stop_reason')!r}): {result_text} "
                f"stderr: {stderr_tail or '(empty)'}"
            )
            error_type = str(data.get("subtype") or "")
            code = classify_status(_to_status(data.get("api_error_status")), error_type)
            if code is None:
                self._raise_if_limited(detail, error_type=error_type)
                raise RuntimeError(detail)
            raise ProviderError(
                code,
                detail,
                provider=PROVIDER_KEY,
                status_code=_to_status(data.get("api_error_status")),
            )

        usage_raw = data.get("usage") or {}
        input_tokens = int(usage_raw.get("input_tokens", 0) or 0)
        cache_read = int(usage_raw.get("cache_read_input_tokens", 0) or 0)
        cache_write = int(usage_raw.get("cache_creation_input_tokens", 0) or 0)
        output_tokens = int(usage_raw.get("output_tokens", 0) or 0)

        usage = LLMUsage(
            prompt_tokens=input_tokens + cache_write + cache_read,
            completion_tokens=output_tokens,
            total_tokens=input_tokens + cache_write + cache_read + output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
        )

        total_cost_usd = data.get("total_cost_usd")
        cost_usd = (
            float(total_cost_usd) if isinstance(total_cost_usd, (int, float)) else None
        )

        if self._session_dir is not None:
            self._session_id = str(data.get("session_id") or "")

        logger.info(
            "claude_code_call",
            model=self._model,
            role=self._role,
            # COM-121/REQ-024: which pool account made the call — the id,
            # never its configuration directory or token.
            account_id=self.account_id,
            # COM-163: the call log says whether this call had the model's
            # tools, so a weak answer can be read against its access.
            mcp_available=mcp_available,
            # COM-168: the timeout that was applied and everything it was
            # computed from, on every call — not only on the one that expires.
            **timeout_record["log"],
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost_usd=cost_usd,
            num_turns=data.get("num_turns"),
            session_id=data.get("session_id"),
            session_resumed=bool(resumed_session_id),
            session_forked=bool(resumed_session_id and fork_session),
            # COM-229: how many tool calls the stream reported — the calls
            # themselves go to the run log, not to this structured log line.
            tool_calls_seen=len(tool_calls),
        )

        return LLMResponse(
            content=data.get("result") or "",
            tool_calls=None,
            usage=usage,
            cost_usd=cost_usd,
            # COM-228/COM-229: the compressed tool-call sequence of this
            # attempt, for the run-log line the gateway writes.
            tool_trace=tool_calls,
        )
