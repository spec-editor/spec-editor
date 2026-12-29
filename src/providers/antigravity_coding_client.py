"""Antigravity CLI (``agy``) coding transport client (open-source core).

Runs the unmodified local ``agy`` binary in headless ``stream-json`` mode
against a target coding workspace under the user's own Google / Antigravity
subscription login (no API keys, no token handling).

Key invariants:
- Never modifies or leaves behind ``.agents/mcp_config.json`` or ``AGENTS.md``
  in the target git repository (any staged MCP config is restored in ``finally``).
- Applies the coder's approved toolset and deny list via session-only
  ``--settings`` (never persisted to ``~/.gemini/antigravity-cli/settings.json``).
- Streams JSONL ``step_update`` events live, feeding the shared stop policy
  (:func:`~src.providers.coding_limits.check_run_limits`) and terminating the
  whole process group immediately on stop, timeout, or cancellation.
- Supports conversation continuation via ``--resume <conversation_id>``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from typing import Any

from src.agents.constants import CODING as CODING_ROLE
from src.agents.constants import GEMINI_SUBSCRIPTION
from src.config import get_logger
from src.config.process_env import mark_test_process_env
from src.providers.account import build_child_env
from src.providers.antigravity_cli_provider import (
    _ALL_ACTIONS,
    _DEFAULT_BINARY,
    _EXTRA_TOOL_RULES,
    _STDERR_TAIL_CHARS,
    _trace_entry,
    classify_agy_error,
    global_mcp_server_names,
    normalize_agy_model_effort,
    render_mcp_config,
)
from src.providers.coding_limits import (
    CodingRunLimits,
    CodingRunStoppedError,
    CompletedToolCalls,
    check_run_limits,
    is_shell_refusal,
)
from src.providers.errors import ProviderError, ProviderErrorCode
from src.providers.mcp_access import (
    CODER_CODE_TOOLS,
    MCP_SERVER_NAME,
    McpAccess,
    build_mcp_access,
)

logger = get_logger(__name__)

_STREAM_READ_LIMIT = 64 * 1024 * 1024
_OVERRUN_LINE_KEEP_BYTES = 4096

#: Environment variables that must never reach ``agy`` so calls run strictly on
#: the user's own subscription login.
_STRIPPED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
    }
)

#: Antigravity CLI tool names that modify files on disk (observed live on agy 1.5.24).
_EDIT_TOOLS: frozenset[str] = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
        "notebook_edit",
        "delete_file",
    }
)

#: Shell execution tools in ``agy``.
_SHELL_TOOLS: frozenset[str] = frozenset({"run_command", "send_command_input"})

#: Parameter names that carry a file path in ``agy`` edit/delete tool calls.
_PATH_PARAM_KEYS: tuple[str, ...] = (
    "Path",
    "TargetFile",
    "FilePath",
    "file_path",
    "path",
)


def _scoped_deny_rule(entry: str) -> tuple[str | None, str | None]:
    """Parse one Claude-vocabulary ``disallowed_tools`` entry.

    Returns ``(bare_tool_name, scoped_agy_deny_rule)``:
    - Bare tool name (``"Bash"``, ``"WebFetch"``) or wildcard scope (``"Bash(*)"``)
      returns ``(tool_name, None)`` so the whole tool is excluded from ``allow``.
    - Scoped pattern (``"Bash(git push*)"``) returns ``(None, "command(git push)")``
      so ``command(*)`` remains allowed while the specific prefix is denied
      (Antigravity evaluates ``Deny > Ask > Allow`` with word-prefix matching).
    """
    raw = str(entry).strip()
    if "(" not in raw or not raw.endswith(")"):
        return (raw or None), None
    tool_name, inner = raw.split("(", 1)
    tool_name = tool_name.strip()
    pattern = inner[:-1].strip()
    if not pattern or pattern == "*":
        return (tool_name or None), None
    base_rule = _EXTRA_TOOL_RULES.get(tool_name)
    if not base_rule:
        return None, None
    action = base_rule.split("(", 1)[0]
    prefix = pattern.rstrip("*").strip()
    if not prefix:
        return tool_name, None
    if "*" in prefix:
        import re

        regex = re.escape(prefix).replace(r"\*", ".*")
        return None, f"{action}(regex:{regex})"
    return None, f"{action}({prefix})"


def render_coding_permissions(
    access: McpAccess | None,
    tool_policy: Mapping[str, Any] | None = None,
    *,
    global_servers: Collection[str] | None = None,
) -> dict[str, Any]:
    """Build session-only ``--settings`` permissions for a coding run.

    Combines ``tool_policy["allowed_tools"]`` / ``disallowed_tools`` (in the
    shared Claude-Code tool vocabulary) with MCP server access. Anything not
    explicitly granted is denied. Scoped entries in ``disallowed_tools`` (such
    as ``Bash(git push*)``) are translated to scoped ``agy`` deny rules without
    stripping the parent tool from ``allow``.
    """
    policy = tool_policy or {}
    raw_allowed = policy.get("allowed_tools")
    if raw_allowed is not None:
        allowed_names = [str(t).split("(", 1)[0] for t in raw_allowed]
    elif access is not None and access.extra_allowed_tools:
        allowed_names = [str(t).split("(", 1)[0] for t in access.extra_allowed_tools]
    else:
        allowed_names = [str(t).split("(", 1)[0] for t in CODER_CODE_TOOLS]

    bare_disallowed: set[str] = set()
    scoped_denies: list[str] = []
    for entry in policy.get("disallowed_tools") or ():
        bare, scoped = _scoped_deny_rule(str(entry))
        if bare:
            bare_disallowed.add(bare)
        if scoped and scoped not in scoped_denies:
            scoped_denies.append(scoped)

    allow: list[str] = []
    if access is not None and access.available and access.config:
        allow.append(f"mcp({MCP_SERVER_NAME}/*)")

    for name in allowed_names:
        if name in bare_disallowed:
            continue
        rule = _EXTRA_TOOL_RULES.get(name)
        if rule and rule not in allow:
            allow.append(rule)

    deny: list[str] = [rule for rule in _ALL_ACTIONS if rule not in allow]
    for rule in scoped_denies:
        if rule not in deny:
            deny.append(rule)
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


@contextlib.contextmanager
def _stage_mcp_config(
    workspace_path: Path, config: dict[str, Any] | None
) -> Iterator[None]:
    """Temporarily stage ``.agents/mcp_config.json`` for the run and restore exact
    prior state in ``finally`` so the target git repository stays spotless."""
    if not config:
        yield
        return

    agents_dir = workspace_path / ".agents"
    config_path = agents_dir / "mcp_config.json"
    existed_dir = agents_dir.exists()
    previous_bytes: bytes | None = None
    if config_path.is_file():
        previous_bytes = config_path.read_bytes()
        try:
            merged = json.loads(previous_bytes.decode("utf-8"))
            if not isinstance(merged, dict):
                merged = {}
        except (ValueError, UnicodeDecodeError):
            merged = {}
        servers = dict(merged.get("mcpServers") or {})
        servers.update(config.get("mcpServers") or {})
        merged["mcpServers"] = servers
        payload = merged
    else:
        payload = config

    agents_dir.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        yield
    finally:
        if previous_bytes is not None:
            config_path.write_bytes(previous_bytes)
        else:
            config_path.unlink(missing_ok=True)
            if not existed_dir:
                with contextlib.suppress(OSError):
                    agents_dir.rmdir()


async def _read_stream_line(reader: asyncio.StreamReader) -> bytes:
    """Read one ``\\n``-terminated line without aborting on oversized tool output."""
    prefix = b""
    overrun = False
    while True:
        try:
            chunk = await reader.readuntil(b"\n")
            return chunk if not overrun else prefix + chunk
        except asyncio.IncompleteReadError as exc:
            return exc.partial if not overrun else prefix + exc.partial
        except asyncio.LimitOverrunError as exc:
            overrun = True
            room = max(_OVERRUN_LINE_KEEP_BYTES - len(prefix), 0)
            if room:
                prefix += await reader.readexactly(min(room, exc.consumed))
                remaining = exc.consumed - min(room, exc.consumed)
                if remaining:
                    await reader.readexactly(remaining)
            else:
                await reader.readexactly(exc.consumed)


def _terminate_proc(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    pid = getattr(proc, "pid", None)
    if pid is not None:
        try:
            os.killpg(pid, signal.SIGTERM)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()


def _kill_proc(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    pid = getattr(proc, "pid", None)
    if pid is not None:
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


def _extract_path(params: Any, workspace_path: Path) -> str:
    if not isinstance(params, Mapping):
        return ""
    for key in _PATH_PARAM_KEYS:
        raw = params.get(key)
        if not raw:
            continue
        p = Path(str(raw))
        try:
            return str(p.resolve().relative_to(workspace_path.resolve()))
        except ValueError:
            return str(raw)
    return ""


def _is_permission_refusal(text: str) -> bool:
    low = text.lower()
    return (
        is_shell_refusal(text)
        or "permission denied by" in low
        or "denied by permission" in low
        or "requires approval" in low
        or "tool is not allowed" in low
    )


class AntigravityCodingClient:
    """Headless ``agy`` coding transport for subscription-backed coding runs."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        account_id: str = "",
        binary: str | None = None,
        workspace_path: str | Path | None = None,
        timeout_s: int = 600,
        limits: CodingRunLimits | None = None,
        tool_policy: dict[str, Any] | None = None,
        on_spawn: Any = None,
        on_exit: Any = None,
        on_item: Any = None,
    ) -> None:
        self.project_path = Path(project_path).resolve()
        self.workspace_path = Path(workspace_path or project_path).resolve()
        self.account_id = account_id
        self.binary = (
            binary or os.environ.get("SPEC_EDITOR_AGY_BINARY") or _DEFAULT_BINARY
        )
        self.timeout_s = max(int(timeout_s or 600), 1)
        self.limits = limits
        self.tool_policy = tool_policy
        self.on_spawn = on_spawn
        self.on_exit = on_exit
        self.on_item = on_item
        self.task_id: str | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self._changed: set[str] = set()
        self._trace: list[dict[str, Any]] = []
        self._session_id: str = ""
        self._last_activity: str = ""
        self._had_edit: bool = False
        self._turns: int = 0

    @property
    def files_changed(self) -> list[str]:
        return sorted(self._changed)

    @property
    def last_activity(self) -> str:
        return self._last_activity

    @property
    def had_edit(self) -> bool:
        return self._had_edit

    @property
    def turns(self) -> int:
        return self._turns

    def terminate(self) -> None:
        _terminate_proc(self.proc)

    def _build_env(self) -> dict[str, str]:
        env = mark_test_process_env(build_child_env(None))
        for key in ("TMPDIR", "HOME", "USER", "LOGNAME"):
            if key not in env and key in os.environ:
                env[key] = os.environ[key]
        for key in _STRIPPED_ENV_KEYS:
            env.pop(key, None)
        return env

    def _build_command(
        self,
        model: str,
        effort: str,
        session_id: str,
        settings: dict[str, Any],
    ) -> list[str]:
        cmd = [
            self.binary,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--print-timeout",
            f"{self.timeout_s}s",
            "--settings",
            json.dumps(settings, separators=(",", ":")),
        ]
        model, effort = normalize_agy_model_effort(model, effort)
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--effort", effort])
        if session_id:
            cmd.extend(["--resume", session_id])
        return cmd

    def _resolve_mcp_access(self) -> McpAccess | None:
        try:
            return build_mcp_access(self.project_path, role=CODING_ROLE)
        except Exception:  # noqa: BLE001 - coding can proceed without spec MCP
            return None

    async def run(
        self,
        task: str,
        model: str = "gemini-4-neon",
        effort: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """Run one coding turn in ``self.workspace_path`` and return the
        normalized coding result dict."""
        self._changed = set()
        self._trace = []
        self._session_id = session_id or ""

        access = self._resolve_mcp_access()
        mcp_config = render_mcp_config(access)
        settings = render_coding_permissions(access, self.tool_policy)
        cmd = self._build_command(model, effort, self._session_id, settings)
        env = self._build_env()
        payload = (
            json.dumps({"event": "user", "message": {"content": task}}) + "\n"
        ).encode("utf-8")

        turns = 0
        last_edit_turn: int | None = None
        last_progress_turn: int | None = None
        self._last_activity = ""
        self._had_edit = False
        self._turns = 0
        completed_calls = CompletedToolCalls()
        refusals = 0
        result_event: dict[str, Any] | None = None

        with _stage_mcp_config(self.workspace_path, mcp_config):
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(self.workspace_path),
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    limit=_STREAM_READ_LIMIT,
                )
            except FileNotFoundError as exc:
                raise ProviderError(
                    ProviderErrorCode.AUTH,
                    f"{GEMINI_SUBSCRIPTION}: '{self.binary}' not found on PATH. "
                    "Install the Antigravity CLI and sign in by running `agy` once.",
                    provider=GEMINI_SUBSCRIPTION,
                ) from exc

            self.proc = proc
            if self.on_spawn is not None:
                self.on_spawn(proc)

            stderr_task = asyncio.create_task(
                proc.stderr.read() if proc.stderr is not None else asyncio.sleep(0, b"")
            )
            try:
                if proc.stdin is not None:
                    proc.stdin.write(payload)
                    await proc.stdin.drain()
                    proc.stdin.close()

                assert proc.stdout is not None
                while True:
                    raw_line = await _read_stream_line(proc.stdout)
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue

                    kind = event.get("event")
                    if kind == "init":
                        cid = event.get("conversation_id")
                        if cid:
                            self._session_id = str(cid)
                        continue
                    if kind == "result":
                        result_event = event.get("result") or event
                        cid = result_event.get("conversation_id")
                        if cid:
                            self._session_id = str(cid)
                        continue
                    if kind is None and "status" in event:
                        result_event = event
                        continue
                    if kind != "step_update":
                        continue

                    su = event.get("step_update") or {}
                    if su.get("state") != "DONE":
                        continue
                    step_type = su.get("step_type")
                    if step_type == "agent_response":
                        turns += 1
                        self._turns = turns
                    elif step_type == "tool":
                        ti = su.get("tool_info") or {}
                        tool_name = str(ti.get("name") or su.get("tool_name") or "")
                        params = ti.get("parameters") or {}
                        output = ti.get("output")
                        error = ti.get("error")

                        trace_item = _trace_entry(ti, tool_name)
                        trace_item["result"] = "error" if error else "ok"
                        self._trace.append(trace_item)
                        summary_target = (
                            params.get("CommandLine")
                            or params.get("Path")
                            or params.get("file_path")
                            or params.get("command")
                            or ""
                        )
                        self._last_activity = (
                            f"{tool_name}: {summary_target}"
                            if summary_target
                            else tool_name
                        )[:200]

                        if tool_name in _EDIT_TOOLS:
                            rel_path = _extract_path(params, self.workspace_path)
                            if rel_path:
                                self._changed.add(rel_path)
                            last_edit_turn = turns
                            self._had_edit = True
                            completed_calls.clear()
                            if tool_name == "delete_file" and rel_path and self.on_item:
                                self.on_item(
                                    {
                                        "type": "fileChange",
                                        "status": "completed",
                                        "changes": [
                                            {"path": rel_path, "kind": "delete"}
                                        ],
                                    }
                                )
                        else:
                            if tool_name in _SHELL_TOOLS and self.on_item:
                                self.on_item({"type": "commandExecution"})
                            outcome_text = str(error or output or "")
                            if _is_permission_refusal(outcome_text):
                                refusals += 1
                            elif completed_calls.record(
                                tool_name, params, outcome_text
                            ):
                                last_progress_turn = turns

                    if self.limits is not None and step_type in (
                        "agent_response",
                        "tool",
                    ):
                        evidence, repeats = completed_calls.most_repeated
                        stop = check_run_limits(
                            self.limits,
                            turns=turns,
                            last_edit_turn=last_edit_turn,
                            repeats=repeats,
                            refusals=refusals,
                            cost_usd=None,
                            repeat_evidence=evidence,
                            last_progress_turn=last_progress_turn,
                        )
                        if stop is not None:
                            _terminate_proc(proc)
                            raise CodingRunStoppedError(stop[0], stop[1])

                returncode = await proc.wait()
                stderr_bytes = await stderr_task
                stderr_text = (
                    stderr_bytes.decode("utf-8", errors="replace")
                    if isinstance(stderr_bytes, (bytes, bytearray))
                    else ""
                )
            except BaseException:
                _terminate_proc(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except (TimeoutError, OSError):
                    _kill_proc(proc)
                    with contextlib.suppress(Exception):
                        await proc.wait()
                stderr_task.cancel()
                with contextlib.suppress(BaseException):
                    await stderr_task
                raise
            finally:
                if self.on_exit is not None:
                    self.on_exit(proc)
                self.proc = None

        stderr_tail = stderr_text[-_STDERR_TAIL_CHARS:].strip()
        if result_event is None:
            code = classify_agy_error(stderr_tail)
            raise ProviderError(
                code,
                f"{GEMINI_SUBSCRIPTION}: agy exited {returncode} with no final result"
                + (f": {stderr_tail}" if stderr_tail else ""),
                provider=GEMINI_SUBSCRIPTION,
            )

        status = str(result_event.get("status") or "")
        if status != "SUCCESS" or returncode != 0:
            error_obj = result_event.get("error") or {}
            error_msg = (
                error_obj.get("message")
                if isinstance(error_obj, Mapping)
                else str(error_obj or "")
            )
            detail = " ".join(part for part in (error_msg, stderr_tail) if part).strip()
            code = classify_agy_error(detail)
            raise ProviderError(
                code,
                f"{GEMINI_SUBSCRIPTION}: agy coding call failed "
                f"(exit={returncode}, status={status!r}): {detail}",
                provider=GEMINI_SUBSCRIPTION,
            )

        raw_usage = result_event.get("usage") or {}
        in_tok = int(raw_usage.get("input_tokens") or 0)
        out_tok = int(raw_usage.get("output_tokens") or 0)
        total_tok = int(raw_usage.get("total_tokens") or (in_tok + out_tok))
        cache_tok = int(raw_usage.get("cache_read_tokens") or 0)
        return {
            "output": str(result_event.get("response") or ""),
            "files_changed": sorted(self._changed),
            "usage": {
                "inputTokens": in_tok,
                "outputTokens": out_tok,
                "totalTokens": total_tok,
                "cachedInputTokens": cache_tok,
            },
            "tool_trace": list(self._trace),
            "session_id": self._session_id,
        }
