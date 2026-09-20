"""LLM provider that shells out to the locally installed ``claude`` CLI in
headless mode, authenticated through the user's **Claude Code subscription
login** (``claude login``) — no API key.

Verified against ``claude --version`` 2.1.276 on this machine (2026-09-19):
``claude -p --output-format json --model <alias> ...`` prints exactly one
JSON object on stdout (``result``, ``usage``, ``total_cost_usd``,
``is_error``, ``stop_reason``, ``session_id``, ``num_turns``, ``modelUsage``,
...); diagnostic/log lines (e.g. an "unrecognized model" notice) go to
stderr, never stdout, so stdout can always be parsed as a single JSON
document.

Command line built by :meth:`ClaudeCodeProvider.complete`::

    claude -p
           --output-format json
           --model <model>
           --tools ""
           --no-session-persistence
           --strict-mcp-config
           --setting-sources ""
           --permission-prompts none
           --system-prompt <flattened system text>
           [extra_args...]

Flag rationale (goal: a pure, deterministic, single-turn text completion —
no tool calling, no state left behind):

- ``-p`` / ``--print``: non-interactive, print-and-exit.
- ``--output-format json``: structured result + usage + cost, instead of
  scraping plain text.
- ``--model <model>``: accepts either a latest-model alias (``sonnet``,
  ``opus``, ``fable``, ``haiku``) or a full model id — both forms are
  passed through as given.
- ``--tools ""``: disables every built-in tool (Bash/Read/Edit/WebFetch/...).
  This is *also* what makes the call single-turn without needing
  ``--max-turns``: with no tool available to call, the model always
  produces one text turn and stops (``num_turns: 1`` in every call made
  while building this provider) — this CLI version's ``--help`` doesn't
  even list a ``--max-turns`` flag, so we don't pass one.
- ``--no-session-persistence``: nothing is written to ``~/.claude/`` for
  this call; it cannot be ``--resume``d.
- ``--strict-mcp-config``: with no ``--mcp-config`` given, this yields zero
  MCP servers — no user/project MCP tool augmentation leaks in.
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
  misleading here since ``--tools ""`` disables every tool and ``cwd`` is a
  throwaway empty temp dir. ``--system-prompt`` is used whenever there is a
  ``SYSTEM`` message (its content) and even when there is none (as
  ``""``), so behaviour never depends on the CLI's own default persona.
- ``cwd`` = a fresh, empty ``tempfile.TemporaryDirectory`` for the call:
  guarantees no project ``CLAUDE.md`` (or anything else) is auto-discovered.
- ``env``: a copy of ``os.environ`` with every key starting with
  ``"CLAUDE"`` removed. When spec-editor itself is run from inside a Claude
  Code session (as happens during spec-editor's own development), the
  ambient environment carries ``CLAUDECODE``, ``CLAUDE_CODE_*``,
  ``CLAUDE_PID``, ``CLAUDE_EFFORT``, ``CLAUDE_AGENT_SDK_VERSION`` — the
  nested ``claude`` invocation can refuse to start (or behave oddly) if
  these leak through. ``PATH``/``HOME`` are untouched (they don't start
  with ``CLAUDE``), so the CLI still resolves its own binary/config/auth.

Not implemented (documented for future work): tool calling via
``claude -p --mcp-config <spec-editor's own MCP server>``, which would let
the CLI's own MCP client call back into spec-editor's tools — a
fundamentally different mechanism from the OpenAI-style function calling
:class:`~src.providers.base.ToolDef` list this provider's ``tools=``
parameter is shaped for, so ``tools`` is simply ignored today and
:meth:`supports_tools` returns ``False``.

Privacy: the prompt/system text sent to the CLI and the ``result`` text it
returns are never logged or journalled here — only token counts, cost, and
call metadata (mirrors every other provider in this package).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import tempfile
from typing import Any

from src.config import get_logger
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolDef,
)

logger = get_logger(__name__)

_DEFAULT_BINARY = "claude"
_DEFAULT_TIMEOUT_S = 180
_STDERR_TAIL_CHARS = 2000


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


def _flatten_messages(messages: list[Message]) -> tuple[str, str]:
    """Split ``messages`` into ``(system_text, prompt_text)`` for the CLI.

    ``system_text`` is every SYSTEM message's content, joined with a blank
    line (goes to ``--system-prompt``). Every other message becomes one
    ``"User: ..."``/``"Assistant: ..."`` block, in original order, joined
    with a blank line — the transcript's last message is whatever the
    caller's own message list ends with (normally the latest USER turn).
    """
    system_parts = [
        m.content for m in messages if m.role == MessageRole.SYSTEM and m.content
    ]
    system_text = "\n\n".join(system_parts)

    blocks: list[str] = []
    for m in messages:
        if m.role == MessageRole.SYSTEM:
            continue
        label = "Assistant" if m.role == MessageRole.ASSISTANT else "User"
        blocks.append(f"{label}: {m.content or ''}")

    return system_text, "\n\n".join(blocks)


def _parse_cli_json(stdout_text: str) -> dict[str, Any]:
    """Parse the CLI's ``--output-format json`` stdout.

    Tries the whole trimmed stdout first (the documented/observed shape:
    exactly one JSON object); falls back to the last non-empty line, in
    case a future CLI version ever emits a stray leading line on stdout
    (never observed in testing, but cheap to tolerate).
    """
    try:
        return json.loads(stdout_text)
    except json.JSONDecodeError:
        pass
    lines = [line for line in stdout_text.splitlines() if line.strip()]
    if lines:
        return json.loads(lines[-1])
    raise json.JSONDecodeError("empty output", stdout_text, 0)


class ClaudeCodeProvider(LLMProvider):
    """LLM provider via the local Claude Code CLI, using the user's
    Claude Code subscription login instead of an API key.

    No tool calling (:meth:`supports_tools` is ``False`` — ``tools=`` is
    always ignored). ``temperature``/``max_tokens`` have no CLI equivalent
    and are silently ignored too — the CLI's own model/effort settings are
    the only levers available.
    """

    def __init__(
        self,
        model: str = "sonnet",
        *,
        binary: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        extra_args: list[str] | None = None,
    ) -> None:
        self._model = model
        self._binary = binary
        self._timeout_s = timeout_s
        self._extra_args = list(extra_args) if extra_args else []

    @property
    def model(self) -> str:
        """This provider's model id (for cost-estimation lookups etc.).

        Prefixed with ``claude-code/`` so a resolved
        :class:`~src.providers.profiles.ProfileProvider` route is
        distinguishable from a direct Anthropic API model id in traces/
        logs — and, as a side effect, still resolves through
        ``data/llm_prices.yaml``'s bundled ``claude-*sonnet*`` /
        ``claude-*opus*`` / ``claude-*haiku*`` globs for cost estimation,
        since :func:`fnmatch.fnmatch` does not treat ``"/"`` specially.
        """
        return f"claude-code/{self._model}"

    @staticmethod
    def _kill_process_group(proc: "asyncio.subprocess.Process") -> None:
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
        """Always ``False`` — every call is spawned with ``--tools ""``.

        Future option (not implemented): ``claude -p --mcp-config
        <spec-editor's own MCP server>`` would let the CLI's own MCP client
        call back into spec-editor's tools. That's a different mechanism
        from the OpenAI-style function-calling ``ToolDef`` list this
        provider's ``tools=`` parameter is shaped for, so it isn't a drop-in
        way to make ``supports_tools()`` return ``True`` here.
        """
        return False

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Run one headless ``claude -p`` call. See the module docstring
        for the exact command line and why each flag is there.

        ``tools`` is ignored (see :meth:`supports_tools`). ``temperature``/
        ``max_tokens`` are ignored — the CLI has no equivalent flag.
        """
        system_text, prompt_text = _flatten_messages(messages)

        args = [
            self._binary,
            "-p",
            "--output-format",
            "json",
            "--model",
            self._model,
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--permission-prompts",
            "none",
            "--system-prompt",
            system_text,
            *self._extra_args,
        ]

        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}

        with tempfile.TemporaryDirectory(prefix="spec-editor-claude-code-") as cwd:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=cwd,
                    env=env,
                    # New session/process group: on timeout we kill the
                    # whole tree (os.killpg below), not just the direct
                    # child. `claude` (or a child it spawns) can hold the
                    # stdout/stderr pipes open even after the direct child
                    # is killed — proc.wait() would then hang forever
                    # waiting for those pipes to reach EOF. Reproduced and
                    # confirmed live while building this provider: a
                    # direct-child-only `proc.kill()` hung indefinitely on
                    # a `claude` invocation that spawns a subprocess of
                    # its own; killpg on the whole group fixed it.
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                raise RuntimeError(
                    f"claude-code: '{self._binary}' not found on PATH. "
                    f"Install Claude Code and run `claude login`, or "
                    f"choose a different LLM provider."
                ) from exc

            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(prompt_text.encode("utf-8")),
                    timeout=self._timeout_s,
                )
            except (asyncio.TimeoutError, TimeoutError):
                self._kill_process_group(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except (asyncio.TimeoutError, TimeoutError):
                    pass  # best-effort reap — never let a stuck kill hang the caller
                raise RuntimeError(
                    f"claude-code: CLI timed out after {self._timeout_s}s "
                    f"(model={self._model!r}) — killed the process."
                ) from None

        returncode = proc.returncode
        stdout_text = stdout.decode("utf-8", errors="replace").strip()
        stderr_tail = stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL_CHARS:]

        if not stdout_text:
            raise RuntimeError(
                f"claude-code: CLI exited {returncode} with no stdout. "
                f"stderr: {stderr_tail or '(empty)'}"
            )

        try:
            data = _parse_cli_json(stdout_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"claude-code: could not parse CLI JSON output "
                f"(exit={returncode}). stderr: {stderr_tail or '(empty)'}. "
                f"stdout (truncated): {stdout_text[:500]!r}"
            ) from exc

        if data.get("is_error") or returncode != 0:
            result_text = data.get("result") or "(no result text)"
            raise RuntimeError(
                f"claude-code: CLI call failed (exit={returncode}, "
                f"stop_reason={data.get('stop_reason')!r}): {result_text} "
                f"stderr: {stderr_tail or '(empty)'}"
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
        cost_usd = float(total_cost_usd) if isinstance(total_cost_usd, (int, float)) else None

        logger.info(
            "claude_code_call",
            model=self._model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost_usd=cost_usd,
            num_turns=data.get("num_turns"),
            session_id=data.get("session_id"),
        )

        return LLMResponse(
            content=data.get("result") or "",
            tool_calls=None,
            usage=usage,
            cost_usd=cost_usd,
        )
