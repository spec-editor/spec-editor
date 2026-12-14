"""Isolated Codex app-server transport for subscription-backed coding."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from src.agents.constants import CHATGPT_SUBSCRIPTION, __version__
from src.config.project_identity import load_project_identity
from src.config.project_registry import registry_home
from src.journal.context import get_run_context
from src.providers.account import build_child_env
from src.providers.base import LLMUsage
from src.providers.chatgpt_auth import (
    ChatGPTAccounts,
    LocalChatGPTTokenSource,
    TokenSource,
)
from src.providers.chatgpt_subscription_provider import SubscriptionResponseError
from src.providers.codex_tool_policy_hook import is_policy_hook_validation_refusal
from src.providers.coding_limits import (
    CodingRunLimits,
    CodingRunStoppedError,
    CompletedToolCalls,
    check_run_limits,
    is_shell_refusal,
)
from src.providers.mcp_access import build_mcp_access
from src.providers.pricing import PriceTable
from src.providers.provider_setup import resolve_role_tool_set
from src.storage.atomic_write import atomic_write, atomic_write_text
from src.tracing import emit_op_event, implements, isolate_coding_op_events

RUNNER_DISPATCH_DIR_ENV = "SPEC_EDITOR_RUNNER_DISPATCH_DIR"
_RUNNER_DISPATCH_POLL_S = 0.05
_CI_TOKEN_ENV_KEYS = frozenset(
    {
        "CI_JOB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GITLAB_PRIVATE_TOKEN",
        "GITLAB_TOKEN",
    }
)
_CI_TOKEN_ENV_SUFFIXES = ("_CI_TOKEN", "_GITHUB_TOKEN", "_GITLAB_TOKEN")


def _strip_ci_tokens(env: dict[str, str]) -> dict[str, str]:
    for key in list(env):
        if key == "SPEC_EDITOR_CHATGPT_ACCESS_TOKEN":
            continue
        upper = key.upper()
        if upper in _CI_TOKEN_ENV_KEYS or upper.endswith(_CI_TOKEN_ENV_SUFFIXES):
            env.pop(key, None)
    return env


def _write_dispatch_response(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(
        path,
        json.dumps(payload),
        prefix=f".{path.name}.{os.getpid()}.",
        suffix=".tmp",
    )


def _build_dispatcher_host_env(project_path: Path) -> dict[str, str]:
    from src.config.process_env import TEST_PROCESS_ENV, is_test_process

    host_env = dict(os.environ)
    for key in (
        RUNNER_DISPATCH_DIR_ENV,
        "CODEX_SANDBOX",
        "CODEX_SANDBOX_NETWORK_DISABLED",
        "SPEC_EDITOR_CODER_SANDBOX",
        "SPEC_EDITOR_CODER_PROVIDER",
        "SPEC_EDITOR_CODER_POLICY",
    ):
        host_env.pop(key, None)
    host_env.setdefault("SPEC_EDITOR_PROJECT", str(project_path))
    if is_test_process():
        host_env[TEST_PROCESS_ENV] = "1"
    return host_env


@implements("COM-1466")
def codex_home_dir(account_id: str) -> Path:
    """Per-account CODEX_HOME ``~/.spec-editor/codex/<account>/``.

    Codex sessions, logs, hook trust and per-run policy files live there,
    never in the OAuth credential directory, which holds credentials only.


    """
    ChatGPTAccounts()._path(account_id)  # Validate the label before using it as a path.
    return registry_home() / "codex" / account_id


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@implements("COM-1467")
def cleanup_run_policy_files(policy_path: Path | None = None) -> int:
    """Remove per-run policy and audit files; return how many were removed.

    With a path (a run's exit) remove that run's files. Without one (the Ops
    tick) sweep the files of runs whose process is dead.


    """
    removed = 0
    if policy_path is not None:
        for path in (policy_path.with_suffix(".audit"), policy_path):
            removed += path.exists()
            path.unlink(missing_ok=True)
        return removed
    for policy in (registry_home() / "codex").glob("*/coder-policy-*.json"):
        pid = policy.name.split("-")[2] if policy.name.count("-") >= 3 else ""
        if pid.isdigit() and _pid_alive(int(pid)):
            continue
        removed += cleanup_run_policy_files(policy)
    return removed


class CodexSubscriptionClient:
    """One subprocess per turn; persisted threads permit resume after token renewal.

    A separate CODEX_HOME prevents ambient API keys, OAuth registrations and
    personal MCP servers from becoming this application's connection.
    """

    def __init__(
        self,
        project_path: Path,
        *,
        account_id: str,
        binary: str = "codex",
        token_source: TokenSource | None = None,
        home: Path | None = None,
        workspace_path: Path | None = None,
        on_spawn: Any = None,
        on_exit: Any = None,
        limits: CodingRunLimits | None = None,
        tool_policy: dict[str, Any] | None = None,
        on_rate_limits: Any = None,
        task_id: str | None = None,
        on_item: Any = None,
    ) -> None:
        self.task_id = task_id
        self.on_item = on_item
        self.on_rate_limits = on_rate_limits
        self.rate_limits: dict[str, Any] = {}
        self.project_path = project_path.resolve()
        self.workspace_path = (workspace_path or project_path).resolve()
        self.account_id = account_id
        self.binary = binary
        self.tokens = token_source or LocalChatGPTTokenSource(account_id)
        store = ChatGPTAccounts()
        store._path(account_id)  # Validate labels before using them as paths.
        self.home = home or codex_home_dir(account_id)
        self.on_spawn, self.on_exit = on_spawn, on_exit
        self.limits = limits
        self.tool_policy = tool_policy
        self._policy_path: Path | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self._sequence = 0
        self.thread_id = ""
        self._terminal: dict[str, Any] | None = None
        self._text: list[str] = []
        self._changed: set[str] = set()
        self._trace: list[dict[str, str]] = []
        self._usage: dict[str, Any] = {}
        self._usage_seen: set[str] = set()
        self._turn_id = ""
        self._turn_active = False
        self._model_calls = 0
        self._last_edit_call: int | None = None
        self._last_progress_call: int | None = None
        self._last_activity: str = ""
        self._completed_calls = CompletedToolCalls()
        self._refusals = 0
        self._policy_hook_refusals = 0
        self._model = ""
        self._prices: PriceTable | None = None

    def command(self, mcp: dict[str, Any]) -> list[str]:
        config: dict[str, Any] = {
            "model_provider": "openai_chatgpt_plan",
            "model_providers.openai_chatgpt_plan.name": "ChatGPT plan",
            "model_providers.openai_chatgpt_plan.base_url": "https://api.openai.com/v1",
            "model_providers.openai_chatgpt_plan.env_key": "SPEC_EDITOR_CHATGPT_ACCESS_TOKEN",
            "model_providers.openai_chatgpt_plan.wire_api": "responses",
            "model_providers.openai_chatgpt_plan.requires_openai_auth": False,
            "model_providers.openai_chatgpt_plan.supports_websockets": False,
            "features.tool_search": False,
            "features.multi_agent": False,
            "features.hooks": True,
            "web_search": "disabled",
            "mcp_servers": mcp,
        }
        args = [self.binary, "app-server", "--listen", "stdio://"]
        for key, value in config.items():
            args.extend(["-c", f"{key}={_toml_value(value)}"])
        return args

    @property
    def files_changed(self) -> list[str]:
        return sorted(self._changed)

    @implements("COM-1818", "COM-1819")
    async def run(
        self, task: str, model: str, effort: str = "", session_id: str = ""
    ) -> dict[str, Any]:
        """Run one turn; a 401 token_expired is retried once on a fresh app-server.

        Each attempt spawns a new app-server with a freshly read token, so it
        reloads the auth. A second token_expired raises an auth incident for the
        account. Every failed turn journals its real error class and task_id.



        """
        with isolate_coding_op_events(self.workspace_path):
            for retry in (True, False):
                try:
                    return await self._run_once(task, model, effort, session_id)
                except SubscriptionResponseError as exc:
                    self._journal_error(exc.code, retried=not retry)
                    if exc.code != "token_expired":
                        raise
                    if not retry:
                        emit_op_event(
                            "codex/auth_incident",
                            "error",
                            "codex_auth_incident",
                            {
                                "account_id": self.account_id,
                                "error_class": "token_expired",
                            },
                            element_id="COM-1818",
                            operation="handle_codex_token_expired",
                            outcome="error",
                        )
                        raise
        raise AssertionError("unreachable")

    @implements("COM-1819")
    def _journal_error(self, code: str, *, retried: bool) -> None:
        """"""
        safe_code = _safe_error_code(code) or "app_server_error"
        emit_op_event(
            "codex/turn_failed",
            "warn",
            "codex_turn_failed",
            {
                "error_class": error_class(safe_code),
                "code": safe_code,
                "task_id": self.task_id,
                "account_id": self.account_id,
                "retried": retried,
            },
            element_id="COM-1819",
            operation="journal_codex_error_class",
        )

    @implements(
        "COM-2790",
        "COM-2880",
        note="subscription coder shells inherit the test mark; coding runs isolate op_events.db from workspace.",
    )
    async def _run_once(
        self, task: str, model: str, effort: str, session_id: str
    ) -> dict[str, Any]:
        with isolate_coding_op_events(self.workspace_path):
            return await self._run_once_isolated(task, model, effort, session_id)

    @implements("REQ-512", "COM-2958")
    async def _run_once_isolated(
        self, task: str, model: str, effort: str, session_id: str
    ) -> dict[str, Any]:
        self._terminal = None
        self._text, self._trace = [], []
        self._changed, self._usage = set(), {}
        self._usage_seen = set()
        self._turn_id, self._turn_active = "", False
        self._model_calls, self._last_edit_call = 0, None
        self._last_progress_call, self._last_activity = None, ""
        self._completed_calls, self._refusals = CompletedToolCalls(), 0
        self._policy_hook_refusals = 0
        self._model = model
        self._prices = PriceTable.load(self.project_path) if self.limits else None
        token = await asyncio.to_thread(self.tokens.access_token)
        before = await asyncio.to_thread(_fallback_state, self.workspace_path)
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        context = get_run_context()
        access = await asyncio.to_thread(
            build_mcp_access,
            self.project_path,
            role="coding",
            run_id=context.get("run_id") or "",
        )
        if not access.available:
            raise SubscriptionResponseError("spec_editor_mcp_unavailable")
        servers: dict[str, Any] = {}
        for name, raw in (access.config or {}).get("mcpServers", {}).items():
            spec = {
                k: v
                for k, v in raw.items()
                if k in ("url", "command", "args", "env", "cwd")
            }
            if "url" in spec:
                # Preserve the shared resolver's registry and run identity.
                spec["http_headers"] = {
                    "X-Project-Key": load_project_identity(self.project_path).key,
                    "X-Agent-Role": "coding",
                    "X-Run-Id": context.get("run_id") or "",
                    **(raw.get("headers") or {}),
                }
            spec["enabled_tools"] = list(resolve_role_tool_set(access))
            # These are the host's explicit read-only model tools. Codex's
            # default MCP approval policy can prompt even with never approvals,
            # making every read fail in an unattended coding turn. Trust only
            # the allowed names; all other tools retain prompting policy.
            spec["default_tools_approval_mode"] = "prompt"
            spec["tools"] = {
                tool: {"approval_mode": "approve"}
                for tool in resolve_role_tool_set(access)
            }
            spec["required"] = True
            servers[name] = spec
        from src.config.process_env import mark_test_process_env

        dispatch_dir = Path(
            tempfile.mkdtemp(prefix=f"coder-runner-dispatch-{os.getpid()}-")
        ).resolve()
        os.chmod(dispatch_dir, 0o700)
        dispatch_stop = asyncio.Event()
        dispatch_task: asyncio.Task[None] | None = None
        effective_run_id = context.get("run_id") or self.task_id or ""
        dispatcher_cmd = self._resolve_runner_dispatcher(effective_run_id)

        env = _strip_ci_tokens(mark_test_process_env(build_child_env(None)))
        env["CODEX_HOME"] = str(self.home)
        env["SPEC_EDITOR_CHATGPT_ACCESS_TOKEN"] = token
        env["SPEC_EDITOR_CODER_PROVIDER"] = CHATGPT_SUBSCRIPTION
        env["SPEC_EDITOR_CODER_SANDBOX"] = "workspace-write"
        env[RUNNER_DISPATCH_DIR_ENV] = str(dispatch_dir)
        try:
            if self.tool_policy is not None:
                from src.providers.codex_tool_policy_hook import (
                    derive_policy_hook_timeout,
                    derive_shell_router_timeout,
                )

                policy_payload = dict(self.tool_policy)
                if policy_payload.get("shell_router_timeout") is None:
                    router_timeout = derive_shell_router_timeout(
                        project=policy_payload.get("project") or self.project_path
                    )
                    policy_payload["shell_router_timeout"] = router_timeout
                else:
                    router_timeout = float(policy_payload["shell_router_timeout"])
                hook_timeout = derive_policy_hook_timeout(router_timeout)
                with atomic_write(
                    self.home / "coder-policy.json",
                    prefix=f"coder-policy-{os.getpid()}-",
                    suffix=".json",
                    replace=False,
                ) as policy_path:
                    policy_path.write_text(json.dumps(policy_payload), encoding="utf-8")
                self._policy_path = policy_path
                env["SPEC_EDITOR_CODER_POLICY"] = str(policy_path)
                hook = Path(__file__).with_name("codex_tool_policy_hook.py")
                command = (
                    shlex.join([sys.executable, str(hook)])
                    + ' "$SPEC_EDITOR_CODER_POLICY"'
                )
                # Hooks are discovered from actual configuration layers; unlike
                # ordinary settings, a -c hooks override is not loaded by Codex.
                # The hook definition is stable; the run-specific path travels in
                # the environment so concurrent runs cannot replace each other's policy.
                config_path = self.home / "config.toml"
                existing = config_path.read_text() if config_path.exists() else ""
                start, end = (
                    "# spec-editor coder policy start",
                    "# spec-editor coder policy end",
                )
                if start in existing:
                    prefix, _, rest = existing.partition(start)
                    _, _, suffix = rest.partition(end)
                    existing = prefix + suffix
                section = (
                    f'\n{start}\n[[hooks.PreToolUse]]\nmatcher = ".*"\n'
                    '[[hooks.PreToolUse.hooks]]\ntype = "command"\n'
                    f"command = {json.dumps(command)}\ntimeout = {hook_timeout}\n{end}\n"
                )
                atomic_write_text(
                    config_path, existing.rstrip() + section, prefix=".policy-config-"
                )
            dispatch_task = asyncio.create_task(
                self._serve_runner_dispatch(dispatch_dir, dispatcher_cmd, dispatch_stop)
            )
            self.proc = await asyncio.create_subprocess_exec(
                *self.command(servers),
                cwd=self.workspace_path,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
                limit=8 * 1024 * 1024,
            )
            if self.on_spawn:
                self.on_spawn(self.proc)
            await self._rpc(
                "initialize",
                {
                    "clientInfo": {
                        "name": "spec_editor",
                        "title": "Spec Editor",
                        "version": __version__,
                    }
                },
            )
            await self._send({"method": "initialized", "params": {}})
            if self._policy_path:
                await self._trust_policy_hook(command)
            params: dict[str, Any] = {
                "model": model,
                "cwd": str(self.workspace_path),
                "approvalPolicy": "never",
                "sandbox": "workspace-write",
            }
            if session_id:
                params["threadId"] = session_id
                params["excludeTurns"] = True
            thread = await self._rpc(
                "thread/resume" if session_id else "thread/start", params
            )
            self.thread_id = thread["thread"]["id"]
            turn: dict[str, Any] = {
                "threadId": self.thread_id,
                "model": model,
                "input": [{"type": "text", "text": task}],
                "cwd": str(self.workspace_path),
                "approvalPolicy": "never",
                "sandboxPolicy": {
                    "type": "workspaceWrite",
                    "writableRoots": [str(self.workspace_path), str(dispatch_dir)],
                    "networkAccess": False,
                },
            }
            if effort:
                turn["effort"] = effort
            self._turn_active = True
            started = await self._rpc("turn/start", turn)
            self._turn_id = self._turn_id or started.get("turn", {}).get("id", "")
            while self._terminal is None:
                await self._dispatch(await self._read())
            if self._terminal.get("status") != "completed":
                error = self._terminal.get("error") or {}
                raise SubscriptionResponseError(_error_code(error))
            mcp_calls = [call for call in self._trace if call["name"] == "mcpToolCall"]
            if mcp_calls and all(call["result"] == "error" for call in mcp_calls):
                # A completed model turn may merely explain that MCP failed.
                # Do not present that infrastructure failure as successful work.
                raise SubscriptionResponseError("spec_editor_mcp_failed")
            self._changed.update(
                await asyncio.to_thread(
                    detect_changed_files, self.workspace_path, before
                )
            )
            audit = self._policy_audit()
            policy_hook_refusals = max(
                self._policy_hook_refusals,
                sum(bool(item.get("validation_refusal")) for item in audit),
            )
            self._policy_hook_refusals = policy_hook_refusals
            return {
                "output": self.final_answer(),
                "files_changed": sorted(self._changed),
                "usage": self._usage,
                "tool_trace": self._trace,
                "session_id": self.thread_id,
                "policy_checks": len(audit),
                "policy_denials": sum(bool(item.get("denied")) for item in audit),
                "policy_hook_refusals": policy_hook_refusals,
            }
        except BaseException:
            self._changed.update(
                await asyncio.to_thread(
                    detect_changed_files, self.workspace_path, before
                )
            )
            raise
        finally:
            await self.close()
            dispatch_stop.set()
            if dispatch_task is not None:
                await asyncio.gather(dispatch_task, return_exceptions=True)
            shutil.rmtree(dispatch_dir, ignore_errors=True)
            if self._policy_path:
                self._policy_hook_refusals = self.policy_hook_refusals
                cleanup_run_policy_files(self._policy_path)
                self._policy_path = None

    @implements("REQ-512")
    def _resolve_runner_dispatcher(self, run_id: str) -> list[str] | None:
        policy = self.tool_policy or {}
        configured = policy.get("runner_dispatcher") or policy.get("shell_router")
        if isinstance(configured, (list, tuple)) and configured:
            return [str(part) for part in configured]
        if isinstance(configured, str) and configured.strip():
            return shlex.split(configured)
        try:
            from src.extensions.registry import get_extension

            build_hook = get_extension("plugin_symbols").resolve(
                "deploy.coder_shell", "hook_command"
            )
        except Exception:  # noqa: BLE001
            build_hook = None
        if callable(build_hook):
            return [
                str(part)
                for part in build_hook(
                    self.project_path,
                    self.workspace_path,
                    run_id=run_id or None,
                    provider=CHATGPT_SUBSCRIPTION,
                    sandboxed=True,
                )
            ]
        return None

    @implements("REQ-512")
    async def _handle_runner_dispatch_request(
        self,
        claim_path: Path,
        res_path: Path,
        dispatcher_cmd: list[str] | None,
    ) -> None:
        if not dispatcher_cmd:
            if res_path.parent.is_dir():
                _write_dispatch_response(
                    res_path,
                    {
                        "status": "error",
                        "error": "no out-of-sandbox runner dispatcher configured",
                    },
                )
            claim_path.unlink(missing_ok=True)
            return
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *dispatcher_cmd,
                "--dispatch-request",
                str(claim_path),
                "--dispatch-response",
                str(res_path),
                cwd=self.workspace_path,
                env=_build_dispatcher_host_env(self.project_path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            _stdout, stderr = await proc.communicate()
            if not res_path.is_file() and res_path.parent.is_dir():
                detail = (
                    stderr.decode("utf-8", "replace").strip() if stderr else ""
                ) or f"runner dispatcher exited with {proc.returncode}"
                _write_dispatch_response(res_path, {"status": "error", "error": detail})
        except BaseException:
            if proc is not None and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except TimeoutError:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    await proc.wait()
            raise
        finally:
            claim_path.unlink(missing_ok=True)

    @implements("REQ-512")
    async def _serve_runner_dispatch(
        self,
        dispatch_dir: Path,
        dispatcher_cmd: list[str] | None,
        stop_event: asyncio.Event,
    ) -> None:
        in_flight: set[asyncio.Task[None]] = set()
        try:
            while not stop_event.is_set():
                if not dispatch_dir.is_dir():
                    break
                for req_path in sorted(dispatch_dir.glob("*.req.json")):
                    stem = req_path.name[: -len(".req.json")]
                    claim_path = dispatch_dir / f"{stem}.run.json"
                    res_path = dispatch_dir / f"{stem}.res.json"
                    try:
                        os.replace(req_path, claim_path)
                    except FileNotFoundError:
                        continue
                    task = asyncio.create_task(
                        self._handle_runner_dispatch_request(
                            claim_path, res_path, dispatcher_cmd
                        )
                    )
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=_RUNNER_DISPATCH_POLL_S
                    )
                except TimeoutError:
                    pass
        finally:
            for task in list(in_flight):
                task.cancel()
            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)

    async def _send(self, message: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        await self.proc.stdin.drain()

    async def _trust_policy_hook(self, command: str) -> None:
        """Trust exactly the application-owned definition, as the TUI does.

        Codex 0.163 accepts the CLI hook-trust flag but does not propagate it
        into app-server threads. Inspect and persist the specific hash instead.
        A missing or disabled policy prevents the unattended turn from starting.
        """
        result = await self._rpc("hooks/list", {"cwds": [str(self.workspace_path)]})
        matching = [
            hook
            for entry in result.get("data", [])
            for hook in entry.get("hooks", [])
            if hook.get("command") == command
            and hook.get("sourcePath") == str(self.home / "config.toml")
            and hook.get("eventName") == "preToolUse"
            and hook.get("enabled")
        ]
        if len(matching) != 1:
            raise SubscriptionResponseError("coder_policy_unavailable")
        hook = matching[0]
        if hook.get("trustStatus") != "trusted":
            await self._rpc(
                "config/batchWrite",
                {
                    "edits": [
                        {
                            "keyPath": "hooks.state",
                            "value": {
                                hook["key"]: {"trusted_hash": hook["currentHash"]}
                            },
                            "mergeStrategy": "upsert",
                        }
                    ],
                    "reloadUserConfig": True,
                },
            )
            checked = await self._rpc(
                "hooks/list", {"cwds": [str(self.workspace_path)]}
            )
            if not any(
                h.get("key") == hook["key"]
                and h.get("currentHash") == hook["currentHash"]
                and h.get("trustStatus") == "trusted"
                and h.get("enabled")
                for entry in checked.get("data", [])
                for h in entry.get("hooks", [])
            ):
                raise SubscriptionResponseError("coder_policy_untrusted")

    async def _read(self) -> dict[str, Any]:
        assert self.proc and self.proc.stdout
        line = await self.proc.stdout.readline()
        if not line:
            raise SubscriptionResponseError("app_server_disconnected")
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except ValueError:
            raise SubscriptionResponseError("invalid_app_server_event") from None

    async def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._sequence += 1
        request_id = self._sequence
        await self._send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self._read()
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise SubscriptionResponseError(_error_code(message["error"]))
                return message.get("result", {})
            await self._dispatch(message)

    @implements("REQ-334")
    def final_answer(self) -> str:
        """The last assistant message of the run: the coder's own report."""
        return next((m for m in reversed(self._text) if m.strip()), "")

    @implements(
        "COM-1699",
        "COM-1464",
        note="every turn's snapshot, not only limit errors.; include the complete call and result.",
    )
    async def _dispatch(self, message: dict[str, Any]) -> None:
        method, params = message.get("method", ""), message.get("params", {})
        if "id" in message and method:
            # No implicit approvals or interactive input in an unattended run.
            await self._send(
                {
                    "id": message["id"],
                    "error": {
                        "code": -32601,
                        "message": "Interactive requests are unavailable in Spec Editor coding runs",
                    },
                }
            )
            raise SubscriptionResponseError("interactive_request_unavailable")
        if (
            params.get("threadId")
            and self.thread_id
            and params["threadId"] != self.thread_id
        ):
            return
        if (
            method == "item/started"
            and params.get("item", {}).get("type") == "agentMessage"
        ):
            self._text.append("")
        elif method == "item/agentMessage/delta":
            if not self._text:
                self._text.append("")
            self._text[-1] += params.get("delta", "")
        elif method == "turn/started":
            self._turn_id = params.get("turn", {}).get("id", "")
        elif method == "thread/tokenUsage/updated" and self._turn_active:
            if self._turn_id and params.get("turnId") != self._turn_id:
                return
            usage = params.get("tokenUsage", {})
            signature = json.dumps(
                usage.get("total", usage.get("last", {})), sort_keys=True
            )
            if signature not in self._usage_seen:
                self._usage_seen.add(signature)
                for key, value in usage.get("last", {}).items():
                    if isinstance(value, int):
                        self._usage[key] = self._usage.get(key, 0) + value
                self._model_calls += 1
                self._feed_stop_policy()
        elif method == "account/rateLimits/updated":
            snapshot = params.get("rate_limits") or {}
            if isinstance(snapshot, dict) and snapshot:
                self.rate_limits = snapshot
                if self.on_rate_limits is not None:
                    self.on_rate_limits(self.account_id, snapshot)
        elif method == "item/completed":
            item = params.get("item", {})
            kind = item.get("type", "")
            if self.on_item is not None:
                self.on_item(item)
            if kind == "fileChange":
                if item.get("status") == "completed":
                    self._last_edit_call = self._model_calls
                    self._completed_calls.clear()
                for change in item.get("changes", []):
                    path = Path(change["path"])
                    path = path if path.is_absolute() else self.workspace_path / path
                    try:
                        self._changed.add(
                            str(path.resolve().relative_to(self.workspace_path))
                        )
                    except ValueError:
                        raise SubscriptionResponseError(
                            "change_outside_workspace"
                        ) from None
            if kind in ("fileChange", "commandExecution", "mcpToolCall"):
                details = (
                    {key: str(item.get(key, "")) for key in ("server", "tool")}
                    if kind == "mcpToolCall"
                    else {}
                )
                self._trace.append(
                    {
                        **details,
                        "name": kind,
                        "purpose": "coding",
                        "output": item.get("aggregatedOutput")
                        or item.get("result")
                        or "",
                        "result": "ok"
                        if item.get("status") == "completed"
                        else "error",
                    }
                )
                refused = item.get("status") == "failed" and any(
                    word in json.dumps(item.get("error") or {}).lower()
                    for word in ("approval", "denied", "refused", "blocked")
                )
                item_blob = json.dumps(item, default=str)
                if is_policy_hook_validation_refusal(item_blob):
                    self._policy_hook_refusals += 1
                shell_refused = is_shell_refusal(item_blob)
                if refused and not shell_refused:
                    self._refusals += 1
                if kind == "commandExecution":
                    self._last_activity = (
                        f"commandExecution: {item.get('command', '')}"[:200]
                    )
                elif kind == "mcpToolCall":
                    self._last_activity = (
                        f"mcpToolCall: {item.get('server', '')}.{item.get('tool', '')}"[
                            :200
                        ]
                    )
                elif kind == "fileChange":
                    paths = ", ".join(
                        str(c.get("path", "")) for c in item.get("changes", [])
                    )
                    self._last_activity = f"fileChange: {paths}"[:200]
                if kind != "fileChange" and not refused and not shell_refused:
                    is_new = self._completed_calls.record(
                        kind,
                        {
                            key: item.get(key)
                            for key in (
                                "server",
                                "tool",
                                "command",
                                "arguments",
                                "cwd",
                            )
                        },
                        {
                            key: item.get(key)
                            for key in (
                                "status",
                                "exitCode",
                                "aggregatedOutput",
                                "result",
                                "error",
                            )
                        },
                    )
                    if is_new:
                        self._last_progress_call = self._model_calls
                self._feed_stop_policy()
        elif method == "turn/completed":
            self._terminal = params.get("turn", {})
        elif method == "error" and not params.get("willRetry", False):
            error = params.get("error") or {}
            raise SubscriptionResponseError(_error_code(error))

    @implements("COM-2337")
    def _feed_stop_policy(self) -> None:
        """Hand the run's turn, usage and edit counters to check_run_limits."""
        if self.limits is None:
            return
        self._refusals = max(
            self._refusals,
            sum(bool(item.get("denied")) for item in self._policy_audit()),
        )
        cost = None
        if self._prices:
            fresh_input = max(int(self._usage.get("inputTokens") or 0), 0)
            completion = max(int(self._usage.get("outputTokens") or 0), 0)
            cache_read = max(int(self._usage.get("cachedInputTokens") or 0), 0)
            cache_write = max(int(self._usage.get("cachedWriteTokens") or 0), 0)
            prompt_tokens = fresh_input + cache_read + cache_write
            cost = self._prices.estimate_cost(
                self._model,
                LLMUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion,
                    total_tokens=max(
                        int(self._usage.get("totalTokens") or 0),
                        prompt_tokens + completion,
                    ),
                    cache_read_tokens=cache_read,
                    cache_write_tokens=cache_write,
                ),
            )
        evidence, repeats = self._completed_calls.most_repeated
        stop = check_run_limits(
            self.limits,
            turns=self._model_calls,
            last_edit_turn=self._last_edit_call,
            repeats=repeats,
            repeat_evidence=evidence,
            refusals=self._refusals,
            cost_usd=cost,
            last_progress_turn=self._last_progress_call,
        )
        if stop:
            raise CodingRunStoppedError(*stop)

    @property
    def last_activity(self) -> str:
        return self._last_activity

    @property
    def had_edit(self) -> bool:
        return self._last_edit_call is not None

    @property
    def turns(self) -> int:
        return self._model_calls

    @property
    @implements("COM-2959", "COM-2959.record_policy_hook_refusals")
    def policy_hook_refusals(self) -> int:
        audit_count = sum(
            bool(item.get("validation_refusal")) for item in self._policy_audit()
        )
        return max(self._policy_hook_refusals, audit_count)

    def _policy_audit(self) -> list[dict]:
        if not self._policy_path:
            return []
        try:
            return [
                json.loads(line)
                for line in self._policy_path.with_suffix(".audit")
                .read_text()
                .splitlines()
            ]
        except (OSError, ValueError):
            return []

    def terminate(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    @implements("REQ-314", note="the session ended: stop whatever it left")
    async def close(self) -> None:
        if self.proc is None:
            return
        self.terminate()
        try:
            await asyncio.wait_for(self.proc.wait(), 5)
        except TimeoutError:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await self.proc.wait()
        finally:
            # in its group, background test runs included.
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            if self.on_exit:
                self.on_exit(self.proc)


def _toml_value(value: Any) -> str:
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(f"{json.dumps(k)} = {_toml_value(v)}" for k, v in value.items())
            + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(value)


_SAFE_ERROR_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_SECRET_CODE_PREFIXES = (
    "sk-",
    "pk-",
    "eyJ",
    "ghp_",
    "gho_",
    "glpat-",
    "xox",
    "AKIA",
)
_OPAQUE_ERROR_CODES = frozenset({"other", "unknown", "error"})


def _safe_error_code(value: Any) -> str | None:
    """Accept a short structured code token; reject prose and secret-like strings."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or not _SAFE_ERROR_CODE_RE.match(candidate):
        return None
    if candidate.startswith(_SECRET_CODE_PREFIXES):
        return None
    return candidate


def _specific_error_code(value: Any) -> str | None:
    code = _safe_error_code(value)
    if code is None or code.lower() in _OPAQUE_ERROR_CODES:
        return None
    return code


def _embedded_json_dicts(text: Any) -> list[dict[str, Any]]:
    if not isinstance(text, str) or "{" not in text:
        return []
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    pos = 0
    for _ in range(4):
        start = text.find("{", pos)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            pos = start + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
        pos = max(end, start + 1)
    return found


def _extract_structured_code(obj: dict[str, Any], depth: int = 0) -> str | None:
    if depth > 3:
        return None
    for key in ("code", "error_code", "errorCode"):
        found = _specific_error_code(obj.get(key))
        if found:
            return found
    for key in ("error", "detail", "data", "additionalDetails"):
        nested = obj.get(key)
        if isinstance(nested, dict):
            found = _extract_structured_code(nested, depth + 1)
            if found:
                return found
        elif isinstance(nested, str):
            for embedded in _embedded_json_dicts(nested):
                found = _extract_structured_code(embedded, depth + 1)
                if found:
                    return found
    for embedded in _embedded_json_dicts(obj.get("message")):
        found = _extract_structured_code(embedded, depth + 1)
        if found:
            return found
    return _specific_error_code(obj.get("type"))


def _http_status_code(obj: dict[str, Any]) -> int | None:
    for key in ("httpStatusCode", "status_code", "status"):
        value = obj.get(key)
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and 100 <= value <= 599
        ):
            return value
    return None


@implements("COM-1819")
def _error_code(error: dict[str, Any]) -> str:
    """Preserve known signals and structured provider codes without echoing arbitrary text."""
    text = json.dumps(error)
    for code in (
        "token_expired",
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_usage_unavailable",
        "usageLimitExceeded",
        "quotaExceeded",
        "serverOverloaded",
    ):
        if code in text:
            return code
    structured = _extract_structured_code(error)
    if structured:
        return structured
    info = error.get("codexErrorInfo")
    if isinstance(info, dict):
        nested = _extract_structured_code(info)
        if nested:
            return nested
        if len(info) == 1:
            variant, payload = next(iter(info.items()))
            safe_variant = _specific_error_code(variant)
            if isinstance(payload, dict):
                payload_code = _extract_structured_code(payload)
                if payload_code:
                    return payload_code
                status = _http_status_code(payload)
                if status is not None:
                    return (
                        f"{safe_variant}_{status}" if safe_variant else f"http_{status}"
                    )
            if safe_variant:
                return safe_variant
    elif isinstance(info, str):
        safe_info = _specific_error_code(info)
        if safe_info:
            return safe_info
    status = _http_status_code(error)
    if status is not None:
        return f"http_{status}"
    if isinstance(info, str) and info.strip().lower() == "other":
        return "other"
    return "app_server_error"


@implements("COM-1819")
def error_class(code: str) -> str:
    """Coarse class of a Codex error code: token_expired, usage_limit, overload, other."""
    if code == "token_expired":
        return "token_expired"
    if code in ("usageLimitExceeded", "quotaExceeded") or code.startswith(
        "subscription_sharing_usage"
    ):
        return "usage_limit"
    if code == "serverOverloaded":
        return "overload"
    return "other"


_IGNORED_DIRS = {".git", ".venv", "node_modules", "__pycache__", "logs", ".spec-editor"}


def _git_candidates(root: Path) -> set[str] | None:
    """Dirty and untracked paths according to git, or None without git."""
    diff = subprocess.run(
        ["git", "diff", "--name-only", "-z", "HEAD"],
        cwd=root,
        capture_output=True,
        timeout=10,
    )
    args = ["git", "ls-files", "--others", "--exclude-standard", "-z"]
    if diff.returncode:
        args.append("--cached")  # An unborn repository has no HEAD.
    files = subprocess.run(args, cwd=root, capture_output=True, timeout=10)
    if files.returncode:
        return None
    raw_paths = (diff.stdout if diff.returncode == 0 else b"") + files.stdout
    return {os.fsdecode(raw) for raw in raw_paths.split(b"\0") if raw}


def _workspace_state(root: Path) -> dict[str, str]:
    """Content id per candidate file so shell edits, dirty files and deletions count.

    Git tracking is the only detector in a git repository; the directory walk
    exists solely for a workspace without git.
    """
    try:
        names = _git_candidates(root)
        use_git = names is not None
        if names is None:
            # Do not follow symlinks or walk dependency caches and logs.
            names = set()
            for directory, dirs, filenames in os.walk(root):
                dirs[:] = [name for name in dirs if name not in _IGNORED_DIRS]
                names.update(
                    str((Path(directory) / name).relative_to(root))
                    for name in filenames
                )
        result: dict[str, str] = {}
        present: list[str] = []
        for name in names:
            path = root / name
            if any(
                part in _IGNORED_DIRS for part in Path(name).parts
            ) or not path.resolve().is_relative_to(root):
                continue
            if path.is_file() and "\n" not in name:
                present.append(name)
            else:
                result[name] = "deleted"
        if use_git and present:
            hashed = subprocess.run(
                ["git", "hash-object", "--stdin-paths"],
                cwd=root,
                input="\n".join(present).encode(),
                capture_output=True,
                timeout=30,
            )
            ids = hashed.stdout.decode().split()
            if hashed.returncode or len(ids) != len(present):
                return {}
            result.update(zip(present, ids))
        else:
            for name in present:
                with (root / name).open("rb") as handle:
                    result[name] = hashlib.file_digest(handle, "sha256").hexdigest()
        return result
    except (OSError, subprocess.SubprocessError):
        return {}


def git_workspace(root: Path) -> bool:
    """Whether ``root`` is inside a git work tree, whose git tracking then
    is the only changed-file detector."""
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and probe.stdout.strip() == b"true"


def _fallback_state(root: Path) -> dict[str, str] | None:
    """The hash-walk state of a workspace without git; ``None`` under git."""
    return None if git_workspace(root) else _workspace_state(root)


@implements("COM-1465")
def detect_changed_files(root: Path, before: dict[str, str] | None) -> set[str]:
    """Paths whose content differs from the ``before`` hash-walk state.

    Only a workspace without git has one: under git (``before`` is None)
    the git tracking of the caller is the one answer and nothing is walked.


    """
    if before is None:
        return set()
    after = _workspace_state(root)
    return {
        path
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path)
    }


@implements("COM-1465")
def resolve_changed_paths(
    root: Path, entries: list[str], candidates: set[str]
) -> list[str]:
    """``files_changed`` as repository-relative paths only.

    An entry that is a sha256 content hash is replaced by the candidate
    paths (the tracker snapshot diff) whose bytes hash to it; a hash no
    candidate matches is dropped, so the done gate never sees a hash.


    """
    digests: dict[str, list[str]] = {}
    resolved: set[str] = set()
    for entry in entries:
        if len(entry) != 64 or any(c not in "0123456789abcdef" for c in entry):
            resolved.add(entry)
            continue
        if not digests:
            for rel in sorted(candidates):
                try:
                    data = (root / rel).read_bytes()
                except OSError:
                    continue
                digests.setdefault(hashlib.sha256(data).hexdigest(), []).append(rel)
        resolved.update(digests.get(entry, []))
    return sorted(resolved)
