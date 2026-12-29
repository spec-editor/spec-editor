"""LLM provider that drives the locally installed Antigravity CLI (``agy``) in
headless mode, authenticated through the user's own **Google Gemini /
Antigravity subscription login** — no API key, no token handling.

Why this shape (see ``Product/research_notes/.../provider_terms_and_platform_risk.md``):
Google sanctions running the *unmodified* harness on the user's own login and
forbids taking its OAuth credentials into another client. So spec-editor never
reads, stores or forwards a Google token: the user signs in by running ``agy``
once, and every call here is a plain ``agy`` process.

Verified against ``agy`` 1.5.24 on this machine (2026-12-04)::

    agy --input-format stream-json --output-format stream-json
        --model <model> [--effort <level>]
        --print-timeout <seconds>s
        --disable-slash-commands
        --settings <json: permission rules of this role>
        [--conversation <id>]                    # resumed turn of an open session
    stdin:  {"event":"user","message":{"content":"<flattened prompt>"}}\\n

- The prompt goes through stdin (a temp file), never through argv, so its size
  is not bounded by ``ARG_MAX``; closing stdin ends the session after the turn.
- ``cwd`` is a fresh temp directory per call (one kept directory per open
  session). It is agy's *workspace*: the provider writes the role's system
  prompt there as ``AGENTS.md`` (agy has no ``--system-prompt`` flag; the
  workspace's ``AGENTS.md`` is obeyed) and the role's MCP access as
  ``.agents/mcp_config.json`` — the workspace-level MCP configuration, which
  accepts ``serverUrl`` + ``headers`` and an ``enabledTools`` allowlist that
  the CLI enforces (a tool outside it is refused).
- ``--settings`` carries session-only permission rules (never saved to the
  user's settings): ``allow`` for the spec-editor MCP server and for the CLI
  tools the role keeps, ``deny`` for everything else. Deny rules hold in every
  execution mode, headless included.
- The tool access *decisions* are exactly the ones every other provider gets
  from :func:`~src.providers.mcp_access.build_mcp_access`: a role-less call or
  the acceptance-criterion judge (:func:`~src.providers.mcp_access.is_single_turn_role`,
  COM-499) gets no MCP server and every tool denied; an agent role gets its own
  allowlist. This module only renders those decisions in agy's format.

Output: NDJSON — one ``init`` event, ``step_update`` events (``agent_response``
text deltas, ``tool`` steps with ``tool_info``) and one ``result`` event
(``status``, ``response``, ``usage``, ``conversation_id``, ``error``,
``finished_reason``). MCP calls appear as the ``call_mcp_tool`` tool with
``ServerName``/``ToolName``/``Arguments``; they are compressed into the same
``tool_trace`` entries :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`
produces (``name`` = bare MCP tool, ``server``, ``element_id``, ``purpose``,
``path``, ``result``, ``output``).

Privacy: prompt text and responses are never logged here — only token counts
and call metadata.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Collection
from pathlib import Path
from typing import Any

from src.agents.constants import GEMINI_SUBSCRIPTION
from src.config import get_logger
from src.extensions.registry import get_extension
from src.providers.account import build_child_env
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolDef,
)
from src.providers.claude_code_provider import (
    ProviderNotStartedError,
    _flatten_messages,
)
from src.providers.errors import (
    ProviderError,
    ProviderErrorCode,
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
from src.tracing import implements_module

implements_module("COM-152", "COM-167", "COM-168", "COM-229", "COM-499")

logger = get_logger(__name__)

#: The provider key in ``llm.models`` and in every run record.
PROVIDER_KEY = GEMINI_SUBSCRIPTION
_DEFAULT_BINARY = "agy"
_STDERR_TAIL_CHARS = 2000
_MAX_PURPOSE_CHARS = 200
#: Extra seconds the process gets past ``--print-timeout`` before it is killed:
#: agy is expected to stop itself at the print timeout and report it.
_KILL_GRACE_S = 30

#: The name agy gives the tool through which every MCP call is made.
_MCP_CALL_TOOL = "call_mcp_tool"
#: The name prefix agy gives an eagerly registered tool of the spec-editor server.
_EAGER_MCP_PREFIX = f"mcp_{MCP_SERVER_NAME}_"

#: Permission actions agy knows (``action(target)`` rules); everything a role
#: is not granted is denied.
_ALL_ACTIONS = (
    "command(*)",
    "write_file(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
)

#: The CLI tools a role may keep besides the model's MCP tools (named in the
#: Claude Code vocabulary :mod:`src.providers.mcp_access` uses) -> the agy
#: permission rule that grants the same capability.
_EXTRA_TOOL_RULES: dict[str, str] = {
    "Read": "read_file(*)",
    "Glob": "read_file(*)",
    "Grep": "read_file(*)",
    "LS": "read_file(*)",
    "Edit": "write_file(*)",
    "Write": "write_file(*)",
    "MultiEdit": "write_file(*)",
    "NotebookEdit": "write_file(*)",
    "Bash": "command(*)",
    "WebFetch": "read_url(*)",
    "WebSearch": "read_url(*)",
}

#: Error wording of the CLI/backend -> shared code. Checked in order; the first
#: match wins. Canonical gRPC status names come first because ``AGY_ERROR``
#: carries them.
_ERROR_PATTERNS: tuple[tuple[re.Pattern[str], ProviderErrorCode], ...] = (
    (
        re.compile(
            r"RESOURCE_EXHAUSTED|quota|usage limit|limit reached|exhausted", re.I
        ),
        ProviderErrorCode.QUOTA,
    ),
    (
        re.compile(r"rate.?limit|too many requests|\b429\b", re.I),
        ProviderErrorCode.RATE_LIMIT,
    ),
    (
        re.compile(
            r"UNAUTHENTICATED|PERMISSION_DENIED|authentication required|not (logged|signed) in|sign in|login required",
            re.I,
        ),
        ProviderErrorCode.AUTH,
    ),
    (
        re.compile(
            r"invalid model selection|not recognized as a known model|INVALID_ARGUMENT|empty prompt",
            re.I,
        ),
        ProviderErrorCode.INVALID_REQUEST,
    ),
    (re.compile(r"DEADLINE_EXCEEDED|timed? ?out", re.I), ProviderErrorCode.TIMEOUT),
    (
        re.compile(r"UNAVAILABLE|INTERNAL|overloaded|server error|\b50[0-9]\b", re.I),
        ProviderErrorCode.SERVER,
    ),
)


def agy_available(binary: str = _DEFAULT_BINARY) -> tuple[bool, str]:
    """``(available, detail)``: is ``binary`` on PATH and does ``--version`` run?

    Never raises; ``detail`` is the version or a short reason.
    """
    path = shutil.which(binary)
    if not path:
        return False, f"'{binary}' not found on PATH"
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=15
        )
    except Exception as exc:  # noqa: BLE001 - a broken check never crashes the caller
        return False, f"'{binary} --version' failed: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:200]
        return False, f"'{binary} --version' exited {result.returncode}: {detail}"
    return True, (result.stdout or result.stderr or "").strip()


# ── Rendering one role's access in agy's format ────────────────────────────


_EFFORT_SUFFIX_ONLY_MODELS: frozenset[str] = frozenset({"gemini-4-carbon"})
_EFFORT_SUFFIX_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})


def normalize_agy_model_effort(model: str, effort: str) -> tuple[str, str]:
    """Fold ``--effort`` into the model ID for agy models that reject ``--effort``."""
    clean_model = (model or "").strip()
    clean_effort = (effort or "").strip().lower()
    if (
        clean_model in _EFFORT_SUFFIX_ONLY_MODELS
        and clean_effort in _EFFORT_SUFFIX_LEVELS
    ):
        return f"{clean_model}-{clean_effort}", ""
    return clean_model, effort


def global_mcp_server_names(config_path: Path | None = None) -> tuple[str, ...]:
    """Return sorted foreign MCP server names from agy's global config file.

    Headless ``agy`` loads ``~/.gemini/config/mcp_config.json`` in addition to
    the workspace ``.agents/mcp_config.json``. Any foreign server listed there
    (other than :data:`MCP_SERVER_NAME`) must be explicitly disabled/denied so
    a call under ``request-review`` never triggers an interactive denial that
    cancels the turn.
    """
    path = config_path or (Path.home() / ".gemini" / "config" / "mcp_config.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return ()
    if not isinstance(payload, dict):
        return ()
    servers = payload.get("mcpServers")
    if not isinstance(servers, dict):
        return ()
    return tuple(
        sorted(
            name
            for name in servers
            if isinstance(name, str) and name and name != MCP_SERVER_NAME
        )
    )


def render_mcp_config(
    access: McpAccess | None,
    *,
    global_servers: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """The workspace ``.agents/mcp_config.json`` for ``access``; ``None``
    when the role gets no MCP server at all.

    The spec-editor server keeps the URL/headers (or the stdio command)
    :func:`~src.providers.mcp_access.build_mcp_access` resolved, and only the
    role's allowlist is enabled — eagerly, so the model sees each tool's
    schema up front instead of guessing argument names. Foreign servers from
    agy's global config are emitted with ``{"disabled": True}`` so headless
    runs cannot invoke them.
    """
    if access is None or not access.available or not access.config:
        return None
    servers = access.config.get("mcpServers") or {}
    source = servers.get(MCP_SERVER_NAME)
    if not isinstance(source, dict):
        return None
    server: dict[str, Any] = {}
    if source.get("url") or source.get("serverUrl"):
        server["serverUrl"] = source.get("url") or source.get("serverUrl")
        if source.get("headers"):
            server["headers"] = dict(source["headers"])
    elif source.get("command"):
        server["command"] = source["command"]
        if source.get("args"):
            server["args"] = list(source["args"])
        if source.get("env"):
            server["env"] = dict(source["env"])
    else:
        return None
    tools = list(access.allowed_tools)
    server["enabledTools"] = tools
    server["tools"] = {name: {"eager": True} for name in tools}
    rendered: dict[str, Any] = {MCP_SERVER_NAME: server}
    foreign = (
        global_mcp_server_names() if global_servers is None else tuple(global_servers)
    )
    for name in sorted(set(foreign)):
        if name and name != MCP_SERVER_NAME:
            rendered[name] = {"disabled": True}
    return {"mcpServers": rendered}


def render_permissions(
    access: McpAccess | None,
    *,
    global_servers: Collection[str] | None = None,
) -> dict[str, Any]:
    """The session-only ``--settings`` of one call: allow what the role was
    granted, deny everything else (deny beats every mode, headless included).
    """
    allow: list[str] = []
    if access is not None and access.available:
        allow.append(f"mcp({MCP_SERVER_NAME}/*)")
        for tool in access.extra_allowed_tools:
            rule = _EXTRA_TOOL_RULES.get(str(tool).split("(", 1)[0])
            if rule and rule not in allow:
                allow.append(rule)
    deny = [rule for rule in _ALL_ACTIONS if rule not in allow]
    if "read_file(*)" not in allow and "write_file(*)" not in allow:
        deny.append("read_file(*)")
    if not any(rule.startswith("mcp(") for rule in allow):
        deny.append("mcp(*)")
    else:
        foreign = (
            global_mcp_server_names()
            if global_servers is None
            else tuple(global_servers)
        )
        for name in sorted(set(foreign)):
            rule = f"mcp({name}/*)"
            if name and name != MCP_SERVER_NAME and rule not in deny:
                deny.append(rule)
    return {
        "toolPermission": "request-review",
        "artifactReviewPolicy": "always-proceed",
        "permissions": {"allow": allow, "deny": deny},
    }


def write_workspace(
    cwd: str | Path, system_text: str, access: McpAccess | None
) -> None:
    """Write the role's ``AGENTS.md`` and MCP config into agy's workspace."""
    root = Path(cwd)
    (root / "AGENTS.md").write_text(system_text or "", encoding="utf-8")
    config = render_mcp_config(access)
    agents_dir = root / ".agents"
    config_path = agents_dir / "mcp_config.json"
    if config is None:
        if config_path.exists():
            config_path.unlink()
        return
    agents_dir.mkdir(exist_ok=True)
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")


# ── Parsing the stream ─────────────────────────────────────────────────────


def _tool_purpose(args: Any) -> str | None:
    if args is None:
        return None
    if isinstance(args, dict):
        for key in (
            "description",
            "Description",
            "file_path",
            "Path",
            "AbsolutePath",
            "CommandLine",
            "command",
            "pattern",
            "Pattern",
            "Query",
            "query",
            "path",
            "element_id",
            "id",
        ):
            value = args.get(key)
            if isinstance(value, str) and value:
                return value[:_MAX_PURPOSE_CHARS]
    text = json.dumps(args, ensure_ascii=False, default=str)
    return text[:_MAX_PURPOSE_CHARS] or None


def _tool_path(args: Any) -> str | None:
    if isinstance(args, dict):
        for key in ("file_path", "path", "Path", "AbsolutePath", "TargetFile"):
            value = args.get(key)
            if isinstance(value, str) and value:
                return value[:_MAX_PURPOSE_CHARS]
    return None


def _tool_element_id(args: Any) -> str | None:
    if isinstance(args, dict):
        value = args.get("element_id")
        if isinstance(value, str) and value:
            return value
    return None


def _trace_entry(tool_info: dict[str, Any], tool_name: str) -> dict[str, Any]:
    """One ``tool_trace`` entry from a tool step's ``tool_info``."""
    params = tool_info.get("parameters") or {}
    name = str(tool_info.get("name") or tool_name or "")
    server: str | None = None
    args: Any = params
    if name == _MCP_CALL_TOOL and isinstance(params, dict):
        server = str(params.get("ServerName") or "") or None
        name = str(params.get("ToolName") or name)
        args = params.get("Arguments")
    elif name.startswith(_EAGER_MCP_PREFIX):
        # An eagerly registered MCP tool is its own agy tool, named
        # ``mcp_<server>_<tool>`` (verified live with agy 1.5.24).
        server = MCP_SERVER_NAME
        name = name[len(_EAGER_MCP_PREFIX) :]
    entry: dict[str, Any] = {
        "name": name,
        "server": server,
        "element_id": _tool_element_id(args),
        "purpose": _tool_purpose(args),
        "result": None,
    }
    if path := _tool_path(args):
        entry["path"] = path
    return entry


def parse_agy_stream(
    stdout_text: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Parse agy's ``--output-format stream-json`` stdout.

    Returns ``(result, tool_trace, init)``. A non-JSON line is skipped.
    Raises :class:`json.JSONDecodeError` when no ``result`` event arrived.
    """
    result: dict[str, Any] | None = None
    init: dict[str, Any] = {}
    steps: dict[int, dict[str, Any]] = {}
    order: list[int] = []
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
        kind = event.get("event")
        if kind is None and "status" in event:
            # A failure before the stream starts (e.g. an unknown --model)
            # can come back as the bare ``json`` envelope instead of an event.
            result = event
            continue
        if kind == "result":
            payload = event.get("result")
            if isinstance(payload, dict):
                result = payload
        elif kind == "init":
            payload = event.get("init")
            if isinstance(payload, dict):
                init = {**payload, "conversation_id": event.get("conversation_id", "")}
        elif kind == "step_update":
            step = event.get("step_update")
            if not isinstance(step, dict) or step.get("step_type") != "tool":
                continue
            raw_info = step.get("tool_info")
            info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
            index = int(step.get("step_index", len(order)))
            entry = steps.get(index)
            if entry is None:
                entry = _trace_entry(info, str(step.get("tool_name") or ""))
                steps[index] = entry
                order.append(index)
            state = step.get("state")
            if state == "DONE":
                entry["result"] = "ok"
                entry["output"] = info.get("output", "")
            elif state == "ERROR":
                entry["result"] = "error"
                error = info.get("error")
                entry["output"] = (
                    error.get("message", "")
                    if isinstance(error, dict)
                    else str(error or "")
                )
    if result is None:
        raise json.JSONDecodeError("no result event in stream", stdout_text, 0)
    return result, [steps[i] for i in order], init


def _agy_error_payload(stderr_text: str) -> dict[str, Any] | None:
    """The ``AGY_ERROR: {...}`` JSON the CLI prints on a backend failure."""
    for line in stderr_text.splitlines():
        marker = line.find("AGY_ERROR")
        if marker < 0:
            continue
        brace = line.find("{", marker)
        if brace < 0:
            continue
        try:
            payload = json.loads(line[brace:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def classify_agy_error(message: str, finished_reason: str = "") -> ProviderErrorCode:
    """The shared code of a failed agy run, from its own words (never a guess
    about the prompt). An unrecognised failure is ``SERVER``: the model was
    reached and something on the far side went wrong."""
    if finished_reason == "print_timeout":
        return ProviderErrorCode.TIMEOUT
    for pattern, code in _ERROR_PATTERNS:
        if pattern.search(message or ""):
            return code
    return ProviderErrorCode.SERVER


# ── The provider ───────────────────────────────────────────────────────────


class AntigravityCliProvider(LLMProvider):
    """LLM provider via the local Antigravity CLI on the user's own Google
    subscription login.

    Same contract as :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`:
    the CLI owns the tool loop (spec-editor's MCP tools are called by agy's own
    MCP client), so :meth:`supports_tools` is ``False``, ``tools=`` is ignored
    and the response carries the final text plus ``tool_trace``.
    """

    def __init__(
        self,
        model: str = "gemini-4-neon",
        *,
        binary: str = _DEFAULT_BINARY,
        timeout_s: int | None = None,
        timeout_config: RoleTimeoutConfig | None = None,
        extra_args: list[str] | None = None,
        role: str = "",
        project_path: str | Path | None = None,
        mcp_access: McpAccess | None = None,
        account_id: str = "",
        effort: str = "",
    ) -> None:
        self._model = model
        self._effort = effort
        self._applied_effort = ""
        self._binary = binary
        self._timeout_override_s = timeout_s
        self._timeout_config = timeout_config or load_role_timeout_config(project_path)
        self._extra_args = list(extra_args) if extra_args else []
        self._role = role
        self._project_path = project_path
        self._mcp_access = mcp_access
        self._mcp_access_injected = mcp_access is not None
        self._mcp_access_context: tuple[str, str, str] | None = None
        self._mcp_access_recorded = False
        self._mcp_failure_context: tuple[str, str, str] | None = None
        self.account_id = account_id
        self._account_unusable = False
        self._session_dir: str | None = None
        self._session_id = ""
        self._session_system_text = ""
        self._resumed_session_id = ""

    # ── identity ──

    @property
    def model(self) -> str:
        """``gemini-subscription/<model>`` — the key the price table looks up."""
        return f"{PROVIDER_KEY}/{self._model}"

    @property
    def provider_key(self) -> str:
        return PROVIDER_KEY

    def supports_tools(self) -> bool:
        """Always ``False``: tools are called by agy's own MCP client."""
        return False

    @property
    def effort(self) -> str:
        """The last call's ``--effort`` value, empty when none was passed."""
        return self._applied_effort

    @property
    def effort_applied(self) -> bool:
        return bool(self._applied_effort)

    @property
    def account_usable(self) -> bool:
        return not self._account_unusable

    def call_env(self) -> dict[str, str]:
        """The allow-listed child environment (``build_child_env``): no
        ``GEMINI_API_KEY``/``GOOGLE_*`` reaches agy, so it runs on the
        subscription login and never on an ambient key; ``HOME``/``USER`` stay
        so the keychain login is found."""
        return build_child_env(None)

    # ── sessions (agy conversations) ──

    def open_session(self) -> bool:
        if self._session_dir is None:
            self._session_dir = tempfile.mkdtemp(prefix="spec-editor-agy-session-")
        return True

    @property
    def session_id(self) -> str:
        return self._session_id

    def resume_session(self, session_id: str) -> None:
        self.open_session()
        self._resumed_session_id = session_id

    def close_session(self) -> None:
        self._session_id = ""
        self._session_system_text = ""
        self._resumed_session_id = ""
        if self._session_dir is not None:
            shutil.rmtree(self._session_dir, ignore_errors=True)
            self._session_dir = None

    # ── access, timeout, limits ──

    def resolve_mcp_access(self) -> McpAccess | None:
        """The role's MCP access — the same decision every provider gets.

        ``None`` for a role-less call and for the judge (COM-499); otherwise
        :func:`~src.providers.factory.grant_headless_role_access`, cached per
        launch context, with one ``mcp/access_resolved`` event per provider.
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
                    self._mcp_access, role=self._role, project_path=self._project_path
                )
        return self._mcp_access

    def resolve_call_timeout(self) -> RoleCallTimeout:
        return compute_role_timeout(
            self._role, config=self._timeout_config, override_s=self._timeout_override_s
        )

    def _raise_if_limited(self, detail: str, *, error_type: str = "") -> None:
        """Hand a limit to the provider-selection plugin (parks the account
        until its reset); a no-op without the plugin."""
        get_extension("provider_selection").raise_for_provider_limit(
            PROVIDER_KEY,
            self._model,
            role=self._role,
            message=detail,
            error_type=error_type,
            account_id=self.account_id,
            project_path=self._project_path,
        )

    # ── the call ──

    def build_args(
        self,
        access: McpAccess | None,
        call_timeout: RoleCallTimeout,
        resumed_session_id: str = "",
    ) -> list[str]:
        """The command line of one call (see the module docstring)."""
        self._applied_effort = self._effort or ""
        cli_model, cli_effort = normalize_agy_model_effort(
            self._model, self._applied_effort
        )
        timeout_s = max(1, int(call_timeout.effective_timeout_s))
        return [
            self._binary,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            cli_model,
            *(["--effort", cli_effort] if cli_effort else []),
            "--print-timeout",
            f"{timeout_s}s",
            "--disable-slash-commands",
            "--settings",
            json.dumps(render_permissions(access), separators=(",", ":")),
            *(["--conversation", resumed_session_id] if resumed_session_id else []),
            *self._extra_args,
        ]

    @staticmethod
    def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def _run_cli(
        self,
        args: list[str],
        prompt_text: str,
        cwd: str,
        env: dict[str, str],
        call_timeout: RoleCallTimeout,
        timeout_record: dict[str, Any],
    ) -> tuple[int | None, bytes, bytes]:
        """Spawn agy once with the prompt as one stream-json ``user`` message
        on stdin; collect its output (live text to the text observer)."""
        message = json.dumps(
            {"event": "user", "message": {"content": prompt_text}}, ensure_ascii=False
        )
        with tempfile.TemporaryFile(prefix="spec-editor-prompt-") as stdin_file:
            stdin_file.write((message + "\n").encode("utf-8"))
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
                    start_new_session=True,
                    limit=64 * 1024 * 1024,
                )
            except FileNotFoundError as exc:
                raise ProviderNotStartedError(
                    PROVIDER_KEY,
                    f"{PROVIDER_KEY}: '{self._binary}' not found on PATH. Install the "
                    "Antigravity CLI and sign in by running `agy` once, or choose a "
                    "different LLM provider.",
                ) from exc
            except OSError as exc:
                raise ProviderNotStartedError(
                    PROVIDER_KEY,
                    f"{PROVIDER_KEY}: '{self._binary}' could not be started: {exc}",
                ) from exc
            try:
                from src.providers.text_stream import emit_text, text_observer

                async def read_stdout() -> bytes:
                    chunks: list[bytes] = []
                    live = text_observer.get() is not None
                    assert proc.stdout is not None
                    while line := await proc.stdout.readline():
                        chunks.append(line)
                        if not live:
                            continue
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeDecodeError):
                            continue
                        step = (
                            event.get("step_update")
                            if isinstance(event, dict)
                            else None
                        )
                        if (
                            isinstance(step, dict)
                            and step.get("step_type") == "agent_response"
                            and step.get("text_delta")
                        ):
                            emit_text(str(step["text_delta"]))
                    return b"".join(chunks)

                async def communicate() -> tuple[bytes, bytes]:
                    assert proc.stderr is not None
                    stdout, stderr = await asyncio.gather(
                        read_stdout(), proc.stderr.read()
                    )
                    await proc.wait()
                    return stdout, stderr

                stdout, stderr = await asyncio.wait_for(
                    communicate(),
                    timeout=call_timeout.effective_timeout_s + _KILL_GRACE_S,
                )
            except asyncio.CancelledError:
                self._kill_process_group(proc)
                await proc.wait()
                raise
            except TimeoutError:
                self._kill_process_group(proc)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=5)
                logger.warning(
                    "agy_call_timed_out",
                    model=self._model,
                    role=self._role,
                    **timeout_record["log"],
                )
                raise RoleCallTimeoutError(
                    call_timeout, detail=f"model={self._model!r} — killed the process."
                ) from None
        return proc.returncode, stdout, stderr

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """One call, retried per the ``gemini-subscription`` policy table.

        A spent quota or an outlasting rate limit goes to the provider-selection
        plugin (which parks the account until its reset); a resumed turn is
        never retried (a retry would lose the conversation it continues).
        """
        calls = 0

        async def attempt() -> LLMResponse:
            nonlocal calls
            calls += 1
            return await self._complete_once(messages)

        try:
            if self._resumed_session_id:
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
                self._raise_if_limited(str(err), error_type=err.detail)
            raise
        response.transport_retry = calls - 1
        return response

    async def _complete_once(self, messages: list[Message]) -> LLMResponse:
        access = self.resolve_mcp_access()
        mcp_available = access is not None and access.available
        if access is not None and not access.available:
            logger.warning(
                "model_access_unavailable",
                role=self._role,
                model=self._model,
                detail=access.warning,
            )
        call_timeout = self.resolve_call_timeout()
        timeout_record = record_effective_timeout(call_timeout)

        system_text, prompt_text = _flatten_messages(messages)
        resumed_session_id, self._resumed_session_id = self._resumed_session_id, ""
        self._session_id = ""
        if resumed_session_id:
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

        args = self.build_args(access, call_timeout, resumed_session_id)
        env = self.call_env()
        call_dir = (
            contextlib.nullcontext(self._session_dir)
            if self._session_dir is not None
            else tempfile.TemporaryDirectory(prefix="spec-editor-agy-")
        )
        with call_dir as cwd:
            write_workspace(cwd, system_text, access if mcp_available else None)
            returncode, stdout, stderr = await self._run_cli(
                args, prompt_text, cwd, env, call_timeout, timeout_record
            )
        stdout_text = stdout.decode("utf-8", errors="replace").strip()
        stderr_text = stderr.decode("utf-8", errors="replace")
        stderr_tail = stderr_text[-_STDERR_TAIL_CHARS:]

        if not stdout_text:
            detail = (
                f"{PROVIDER_KEY}: agy exited {returncode} with no output. "
                f"stderr: {stderr_tail or '(empty)'}"
            )
            code = classify_agy_error(stderr_tail)
            if code in (
                ProviderErrorCode.RATE_LIMIT,
                ProviderErrorCode.QUOTA,
                ProviderErrorCode.AUTH,
            ):
                raise ProviderError(
                    code, detail, provider=PROVIDER_KEY, detail=code.value
                )
            raise ProviderError(
                ProviderErrorCode.EMPTY_RESPONSE, detail, provider=PROVIDER_KEY
            )

        try:
            data, tool_trace, _init = parse_agy_stream(stdout_text)
        except json.JSONDecodeError as exc:
            raise ProviderError(
                ProviderErrorCode.EMPTY_RESPONSE,
                f"{PROVIDER_KEY}: no result event (exit={returncode}). "
                f"stderr: {stderr_tail or '(empty)'}",
                provider=PROVIDER_KEY,
            ) from exc

        status = str(data.get("status") or "")
        finished_reason = str(data.get("finished_reason") or "")
        if status != "SUCCESS" or returncode not in (0, None):
            agy_error = _agy_error_payload(stderr_text)
            error_text = (
                " ".join(
                    part
                    for part in (
                        str(data.get("error") or ""),
                        json.dumps(agy_error) if agy_error else "",
                    )
                    if part
                )
                or stderr_tail
                or status
            )
            detail = (
                f"{PROVIDER_KEY}: agy call failed (exit={returncode}, status={status!r}, "
                f"finished_reason={finished_reason!r}): {error_text[:_STDERR_TAIL_CHARS]}"
            )
            code = classify_agy_error(error_text, finished_reason)
            if code is ProviderErrorCode.TIMEOUT:
                raise RoleCallTimeoutError(
                    call_timeout, detail=f"model={self._model!r} — agy print timeout."
                )
            raise ProviderError(code, detail, provider=PROVIDER_KEY, detail=code.value)

        usage_raw = data.get("usage") or {}
        input_tokens = int(usage_raw.get("input_tokens", 0) or 0)
        cache_read = int(usage_raw.get("cache_read_tokens", 0) or 0)
        output_tokens = int(usage_raw.get("output_tokens", 0) or 0)
        usage = LLMUsage(
            prompt_tokens=input_tokens + cache_read,
            completion_tokens=output_tokens,
            total_tokens=input_tokens + cache_read + output_tokens,
            cache_read_tokens=cache_read,
        )
        if self._session_dir is not None:
            self._session_id = str(data.get("conversation_id") or "")

        logger.info(
            "agy_call",
            model=self._model,
            role=self._role,
            account_id=self.account_id,
            mcp_available=mcp_available,
            **timeout_record["log"],
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            thinking_tokens=int(usage_raw.get("thinking_tokens", 0) or 0),
            num_turns=data.get("num_turns"),
            conversation_id=data.get("conversation_id"),
            session_resumed=bool(resumed_session_id),
            tool_calls_seen=len(tool_trace),
        )
        content = str(data.get("response") or "").rstrip("\n")
        if not content.strip():
            raise ProviderError(
                ProviderErrorCode.EMPTY_RESPONSE,
                f"{PROVIDER_KEY}: agy returned empty response "
                f"(tool_calls={len(tool_trace)}, finished_reason={finished_reason!r})",
                provider=PROVIDER_KEY,
                detail="empty_response",
            )
        return LLMResponse(
            content=content,
            tool_calls=None,
            usage=usage,
            cost_usd=None,
            tool_trace=tool_trace,
        )

    # ── login / quota (no model call) ──

    async def usage_report(self) -> dict[str, Any]:
        """``agy usage --json`` parsed; raises :class:`ProviderError` (AUTH
        when the CLI is not signed in)."""
        with tempfile.TemporaryDirectory(prefix="spec-editor-agy-usage-") as cwd:
            try:
                proc = await asyncio.create_subprocess_exec(
                    self._binary,
                    "usage",
                    "--json",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=cwd,
                    env=self.call_env(),
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                raise ProviderNotStartedError(
                    PROVIDER_KEY, f"{PROVIDER_KEY}: '{self._binary}' not found on PATH."
                ) from exc
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            except TimeoutError:
                self._kill_process_group(proc)
                raise ProviderError(
                    ProviderErrorCode.TIMEOUT,
                    f"{PROVIDER_KEY}: agy usage timed out",
                    provider=PROVIDER_KEY,
                ) from None
        return parse_usage_report(
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
            proc.returncode,
        )

    async def verify_account_identity(self) -> bool:
        """Whether the agy login answers (``agy usage``, no model call). On a
        missing login journals ``provider/login-failed`` and marks the account
        unusable."""
        try:
            await self.usage_report()
            return True
        except ProviderError as err:
            if err.code is not ProviderErrorCode.AUTH:
                return True
        self._account_unusable = True
        from src.tracing import emit_op_event

        emit_op_event(
            "provider/login-failed",
            "error",
            "provider/login-failed",
            {"account_id": self.account_id, "provider": PROVIDER_KEY},
            project_path=self._project_path,
            element_id="COM-297",
            delivery=True,
            operation="provider/login-failed",
            outcome="error",
        )
        return False


def usage_report_sync(
    *, binary: str = _DEFAULT_BINARY, timeout_s: int = 120
) -> dict[str, Any]:
    """Synchronous ``agy usage --json`` (safe inside or outside an event loop)."""
    env = AntigravityCliProvider(binary=binary).call_env()
    with tempfile.TemporaryDirectory(prefix="spec-editor-agy-usage-") as cwd:
        try:
            proc = subprocess.run(
                [binary, "usage", "--json"],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=min(timeout_s, 120),
            )
        except FileNotFoundError as exc:
            raise ProviderNotStartedError(
                PROVIDER_KEY, f"{PROVIDER_KEY}: '{binary}' not found on PATH."
            ) from exc
        except subprocess.TimeoutExpired:
            raise ProviderError(
                ProviderErrorCode.TIMEOUT,
                f"{PROVIDER_KEY}: agy usage timed out",
                provider=PROVIDER_KEY,
            ) from None
    return parse_usage_report(proc.stdout, proc.stderr, proc.returncode)


def parse_agy_models(text: str) -> list[dict[str, str]]:
    """``agy models`` stdout -> ``[{"id": slug, "name": display}]`` (handles
    both the tab-separated piped format and the space-padded TTY format, and
    skips spinner frames)."""
    models: list[dict[str, str]] = []
    for raw in re.split(r"[\r\n]+", text or ""):
        match = re.match(r"^([a-z0-9][a-z0-9.\-]*)(?:\t+|\s{2,})(\S.*)$", raw.strip())
        if match:
            models.append({"id": match.group(1), "name": match.group(2).strip()})
    return models


def list_agy_models(
    binary: str = _DEFAULT_BINARY, timeout_s: int = 300
) -> list[dict[str, str]]:
    """The model slugs the signed-in account may use (``agy models``).

    No model call. Raises :class:`ProviderError` (AUTH when not signed in).
    """
    with tempfile.TemporaryDirectory(prefix="spec-editor-agy-models-") as cwd:
        try:
            result = subprocess.run(
                [binary, "models"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                cwd=cwd,
                env=build_child_env(None),
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise ProviderNotStartedError(
                PROVIDER_KEY, f"{PROVIDER_KEY}: '{binary}' not found on PATH."
            ) from exc
    models = parse_agy_models(result.stdout)
    if result.returncode != 0 or not models:
        message = (
            result.stderr or result.stdout or f"exit {result.returncode}"
        ).strip()
        code = classify_agy_error(message)
        raise ProviderError(
            code,
            f"{PROVIDER_KEY}: agy models failed: {message[-_STDERR_TAIL_CHARS:]}",
            provider=PROVIDER_KEY,
            detail=code.value,
        )
    return models


def clean_agy_conversations(
    *,
    older_than: str = "24h",
    keep_recent: int = 20,
    binary: str = _DEFAULT_BINARY,
    timeout_s: int = 30,
) -> bool:
    """Prune old conversations left behind by headless ``agy`` calls.

    Best-effort maintenance: returns ``True`` when the CLI exited 0, ``False``
    on any error (never raises and never touches active conversations).
    """
    path = shutil.which(binary)
    if not path:
        return False
    try:
        result = subprocess.run(
            [
                path,
                "conversations",
                "clean",
                "--older-than",
                older_than,
                "--keep-recent",
                str(max(0, int(keep_recent))),
                "--yes",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=build_child_env(None),
            stdin=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001 - best-effort maintenance
        return False
    return result.returncode == 0


def parse_usage_report(
    stdout_text: str, stderr_text: str = "", returncode: int | None = 0
) -> dict[str, Any]:
    """Normalise ``agy usage --json`` into ``{"groups": [{name, windows:
    {window: {used_percent, resets_at}}}]}``; raises :class:`ProviderError`."""
    try:
        data = (
            json.loads(stdout_text.strip().splitlines()[-1])
            if stdout_text.strip()
            else {}
        )
    except (json.JSONDecodeError, IndexError):
        data = {}
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        message = str(data.get("error") or "") if isinstance(data, dict) else ""
        message = (
            message or stderr_text.strip()[-_STDERR_TAIL_CHARS:] or f"exit {returncode}"
        )
        code = classify_agy_error(message)
        if code is ProviderErrorCode.SERVER and re.search(
            "auth|login|sign", message, re.I
        ):
            code = ProviderErrorCode.AUTH
        raise ProviderError(
            code,
            f"{PROVIDER_KEY}: agy usage failed: {message}",
            provider=PROVIDER_KEY,
            detail=code.value,
        )
    from src.providers.subscriptions import normalize_window_share

    groups = []
    for group in ((data.get("command") or {}).get("data") or {}).get("groups") or []:
        windows: dict[str, dict[str, Any]] = {}
        for bucket in group.get("buckets") or []:
            if bucket.get("remaining_fraction") is None:
                continue
            windows[str(bucket.get("window") or bucket.get("id"))] = (
                normalize_window_share(
                    {
                        "remaining_percent": float(bucket["remaining_fraction"])
                        * 100.0,
                        "resets_at": bucket.get("reset_time"),
                    },
                    remaining=True,
                )
            )
        groups.append({"name": group.get("name", ""), "windows": windows})
    return {"groups": groups}
