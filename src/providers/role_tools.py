"""Provider-neutral MCP tool execution for roles using function-calling models.

CLI providers already own their tool loop. This adapter supplies the same role
permissions to a plain LLMProvider when the caller requests a complete agent
answer without supplying its own tools (notably source analysis).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
from pathlib import Path

import httpx

from src.code_index.markers import resolve_code_repos
from src.config.project_identity import load_project_identity
from src.journal.context import get_run_context
from src.providers.account import AccountIsolation, build_child_env
from src.providers.base import (
    LLMProvider,
    LLMUsage,
    Message,
    MessageRole,
    ToolDef,
)
from src.providers.factory import grant_headless_role_access
from src.providers.mcp_access import (
    McpAccess,
    ToolCallBudget,
    emit_mcp_access_resolved,
)
from src.providers.pricing import PriceTable
from src.providers.provider_setup import resolve_role_tool_set
from src.tracing import implements


class RoleToolsError(RuntimeError):
    transport = True


@implements("COM-2729")
class McpRoleSession:
    """One bounded HTTP or stdio connection, scoped to the served project."""

    def __init__(
        self,
        project: Path,
        role: str,
        access: McpAccess,
        *,
        config_dir: str | Path | None = None,
    ):
        self.project, self.role, self.access = project, role, access
        self.config_dir = (
            Path(config_dir).expanduser().resolve() if config_dir else None
        )
        self.http: httpx.AsyncClient | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self.sequence = 0

    async def __aenter__(self):
        server = next(
            iter((self.access.config or {}).get("mcpServers", {}).values()), None
        )
        if server is None:
            raise RoleToolsError("Role model access is unavailable")
        self.server = server
        try:
            if "url" in server:
                self.http = httpx.AsyncClient(
                    timeout=60,
                    headers={
                        "X-Project-Key": load_project_identity(self.project).key,
                        "X-Agent-Role": self.role,
                        "X-Run-Id": get_run_context().get("run_id") or "",
                        **(server.get("headers") or {}),
                    },
                )
            else:
                account = (
                    AccountIsolation(account_id=self.role, config_dir=self.config_dir)
                    if self.config_dir is not None
                    else None
                )
                self.proc = await asyncio.create_subprocess_exec(
                    server["command"],
                    *server.get("args", []),
                    cwd=server.get("cwd") or self.project,
                    env={**build_child_env(account), **server.get("env", {})},
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=True,
                    limit=8 * 1024 * 1024,
                )
            await self.rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "spec_editor_roles", "version": "1"},
                },
            )
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def rpc(self, method: str, params: dict) -> dict:
        self.sequence += 1
        request = {
            "jsonrpc": "2.0",
            "id": self.sequence,
            "method": method,
            "params": params,
        }
        try:
            if self.http:
                response = await self.http.post(self.server["url"], json=request)
                response.raise_for_status()
                result = response.json()
            else:
                assert self.proc and self.proc.stdin and self.proc.stdout
                self.proc.stdin.write((json.dumps(request) + "\n").encode())
                await self.proc.stdin.drain()
                while True:
                    line = await asyncio.wait_for(self.proc.stdout.readline(), 60)
                    if not line:
                        raise RoleToolsError("Role MCP server disconnected")
                    result = json.loads(line)
                    if result.get("id") == self.sequence:
                        break
            if "error" in result:
                raise RoleToolsError("Role MCP request failed")
            return result.get("result", {})
        except (httpx.HTTPError, ValueError) as exc:
            raise RoleToolsError("Role MCP transport failed") from exc

    async def __aexit__(self, *_args):
        if self.http:
            await self.http.aclose()
        if self.proc:
            if self.proc.returncode is None:
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await self.proc.wait()


class RoleToolProvider(LLMProvider):
    """Keep model/account selection and the underlying provider interchangeable."""

    def __init__(
        self,
        provider: LLMProvider,
        project_path: str | Path,
        role: str,
        *,
        max_rounds: int = 60,
        timeout_s: float = 1200,
        max_tool_result_chars: int = 16000,
        max_tool_history_chars: int = 96000,
    ):
        self.provider = provider
        self.project_path = Path(project_path).resolve()
        self.role = role
        self.max_rounds, self.timeout_s = max_rounds, timeout_s
        if (
            max_tool_result_chars < 1024
            or max_tool_history_chars < max_tool_result_chars
        ):
            raise ValueError(
                "Tool history budget must fit a tool result of at least 1024 characters"
            )
        self.max_tool_result_chars = max_tool_result_chars
        self.max_tool_history_chars = max_tool_history_chars

    @property
    def model(self):
        return self.provider.model

    @property
    def provider_key(self):
        return self.provider.provider_key

    @property
    def account_id(self):
        return self.provider.account_id

    @property
    def _effort(self):
        return getattr(self.provider, "_effort", "")

    def supports_tools(self):
        return self.provider.supports_tools()

    async def models(self):
        return await self.provider.models()

    def _read_file(self, arguments: dict) -> dict:
        raw = arguments.get("file_path") or arguments.get("path") or ""
        path = Path(raw)
        path = (path if path.is_absolute() else self.project_path / path).resolve()
        roots = [self.project_path, *resolve_code_repos(self.project_path)]
        if not any(path.is_relative_to(Path(root).resolve()) for root in roots):
            return {"error": "File is outside the project's repositories"}
        offset = max(0, int(arguments.get("offset", 1)) - 1)
        limit = min(2000, max(1, int(arguments.get("limit", 500))))
        try:
            lines = path.read_text().splitlines()
            return {
                "file": str(path),
                "content": "\n".join(
                    f"{path}:{i}: {line}"
                    for i, line in enumerate(lines[offset : offset + limit], offset + 1)
                ),
                "total_lines": len(lines),
            }
        except (OSError, UnicodeError):
            return {"error": "File cannot be read as text"}

    def _tool_content(self, result: dict) -> str:
        content = json.dumps(result, default=str)
        if len(content) <= self.max_tool_result_chars:
            return content
        # Keep the result valid JSON and make missing evidence explicit. A
        # directory/module read may otherwise include the entire project.
        preview = content[: self.max_tool_result_chars // 2]
        payload = {
            "truncated": True,
            "original_characters": len(content),
            "guidance": "Result is a preview. Read individual element IDs or use narrower search, offset and limit; do not treat omitted content as absent.",
            "preview": preview,
        }
        encoded = json.dumps(payload)
        while len(encoded) > self.max_tool_result_chars:
            preview = preview[: len(preview) // 2]
            payload["preview"] = preview
            encoded = json.dumps(payload)
        return encoded

    def _compact_tool_history(self, history: list[Message]) -> None:
        size = sum(len(m.content or "") for m in history if m.role == MessageRole.TOOL)
        for i, message in enumerate(history):
            if size <= self.max_tool_history_chars:
                break
            if message.role != MessageRole.TOOL or len(message.content or "") < 256:
                continue
            content = json.dumps(
                {
                    "compacted": True,
                    "guidance": "Earlier tool evidence was removed to keep the context bounded. Read it again with a narrower request if needed.",
                }
            )
            size -= len(message.content or "") - len(content)
            # Preserve tool-call pairing and all assistant reasoning items.
            history[i] = message.model_copy(update={"content": content})

    @implements("COM-2267")
    async def complete(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        """Run the role with its headless MCP grant."""
        if tools is not None:
            # The caller owns this loop (chat/dialogue/memory tools); do not
            # consume its tool calls or replace its chosen tool surface.
            return await self.provider.complete(
                messages, tools, temperature, max_tokens
            )
        async with asyncio.timeout(self.timeout_s):
            access = await asyncio.to_thread(
                grant_headless_role_access,
                self.project_path,
                self.role,
                run_id=get_run_context().get("run_id") or "",
            )
            emit_mcp_access_resolved(
                access, role=self.role, project_path=self.project_path
            )
            if not access.available:
                raise RoleToolsError("Role model access is unavailable")
            async with McpRoleSession(self.project_path, self.role, access) as session:
                advertised = (await session.rpc("tools/list", {})).get("tools", [])
                schemas = [
                    ToolDef(
                        name=t["name"],
                        description=t.get("description", ""),
                        parameters=t.get("inputSchema", {}),
                    )
                    for t in advertised
                    if t["name"] in resolve_role_tool_set(access)
                ]
                permitted = {tool.name for tool in schemas}
                if "Read" in access.extra_allowed_tools:
                    schemas.append(
                        ToolDef(
                            name="Read",
                            description="Read a text file in the project's code repositories.",
                            parameters={
                                "type": "object",
                                "properties": {
                                    "file_path": {"type": "string"},
                                    "offset": {"type": "integer"},
                                    "limit": {"type": "integer"},
                                },
                                "required": ["file_path"],
                            },
                        )
                    )
                    permitted.add("Read")
                history = list(messages)
                usage, trace = LLMUsage(), []
                budget = ToolCallBudget()
                prices = PriceTable.load(self.project_path)
                for _ in range(self.max_rounds):
                    self._compact_tool_history(history)
                    response = await self.provider.complete(
                        history, schemas, temperature, max_tokens
                    )
                    for name in type(usage).model_fields:
                        setattr(
                            usage,
                            name,
                            getattr(usage, name) + getattr(response.usage, name),
                        )
                    budget.charge(prices.estimate_cost(self.model, response.usage) or 0)
                    if not response.tool_calls:
                        return response.model_copy(
                            update={"usage": usage, "tool_trace": trace}
                        )
                    history.append(
                        Message(
                            role=MessageRole.ASSISTANT,
                            content=response.content or "",
                            tool_calls=response.tool_calls,
                            response_items=response.response_items,
                        )
                    )
                    for call in response.tool_calls:
                        exhausted = budget.request(call.name)
                        if call.name not in permitted:
                            result = {"error": "Tool is not permitted for this role"}
                        elif exhausted:
                            result = {"error": exhausted}
                        elif call.name == "Read":
                            result = await asyncio.to_thread(
                                self._read_file, call.arguments
                            )
                        else:
                            result = await session.rpc(
                                "tools/call",
                                {"name": call.name, "arguments": call.arguments},
                            )
                        failed = bool(result.get("error") or result.get("isError"))
                        output = self._tool_content(result)
                        trace.append(
                            {
                                "name": call.name,
                                "purpose": "role model access",
                                "result": "error" if failed else "ok",
                                "element_id": call.arguments.get("element_id"),
                                "path": call.arguments.get("file_path")
                                or call.arguments.get("path"),
                                "output": output,
                            }
                        )
                        history.append(
                            Message(
                                role=MessageRole.TOOL,
                                tool_call_id=call.id,
                                content=output,
                            )
                        )
                raise RoleToolsError("Role tool loop exceeded its round limit")
