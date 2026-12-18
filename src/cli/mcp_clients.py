"""Registry of agent-environment adapters for ``spec-editor mcp install``.

Each adapter declares where the client keeps its MCP servers, the entry shape
it expects, and the documentation the format was taken from (``doc``) with the
date it was checked (``checked``).

"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.tracing import implements, implements_module

implements_module("COM-1321", "COM-1322", "COM-1325", "COM-2129", "COM-2983")


SERVER_NAME = "spec-editor"


@dataclass(frozen=True)
class Client:
    name: str
    doc: str
    checked: str
    fmt: str  # "json" | "toml"
    path: Callable[[Path], Path]
    key: str = "mcpServers"
    http: str | None = None  # name of the URL field when the client takes HTTP
    mandatory: bool = False
    binary: str | None = None  # executable whose presence means "installed"
    home_dir: Callable[[], Path] | None = (
        None  # directory whose presence means "installed"
    )
    instruction_file: str | None = (
        None  # project-relative coding-agent instruction file (COM-2983)
    )
    skills_dir: str | None = (
        None  # project-relative skills folder when assistant does not read .agents/skills (COM-2129)
    )

    def entry(self, project: Path, url: str | None) -> dict[str, Any]:
        if self.name == "deepseek-harness":
            if url:
                return {
                    "transport": "streamable-http",
                    "url": url,
                    "failOnStartupError": False,
                }
            return {
                "transport": "stdio",
                "command": "spec-editor",
                "args": ["mcp", "-p", str(project)],
                "failOnStartupError": False,
            }
        if url and self.http:
            if self.name == "claude-code":
                return {"type": "http", self.http: url}
            return {self.http: url}
        if self.name == "opencode":
            return {
                "type": "local",
                "command": ["spec-editor", "mcp", "-p", str(project)],
            }
        if self.name == "zed":
            return {"command": "spec-editor", "args": ["mcp", "-p", str(project)]}
        return {"command": "spec-editor", "args": ["mcp", "-p", str(project)]}

    @implements(
        "COM-1321.mcp_install_cmd",
        note="the path digest keeps projects with",
        silent=True,
    )
    def server_name(self, project: Path) -> str:
        """Entry name: one per project in a file shared by projects (COM-1321).

        the same folder name apart; the slug stays a valid bare TOML key.
        """
        if self.path(Path("/a")) == self.path(Path("/b")):
            slug = re.sub(r"[^A-Za-z0-9_-]+", "-", project.name)
            digest = hashlib.sha256(str(project).encode()).hexdigest()[:6]
            if self.name == "deepseek-harness":
                # @deepseek-ai/dsh-mcp-client caps serverName at 32 chars [A-Za-z0-9_-].
                max_slug = max(1, 32 - len(SERVER_NAME) - len(digest) - 2)
                trimmed = slug[:max_slug].strip("-_") or "proj"
                return f"{SERVER_NAME}-{trimmed}-{digest}"
            return f"{SERVER_NAME}-{slug}-{digest}"
        return SERVER_NAME

    def project_file(self, project: Path) -> str | None:
        """Path relative to the project when the client file lives inside it (it holds
        absolute machine paths, so git ignores it); None for a file outside."""
        f = self.path(project)
        return str(f.relative_to(project)) if f.is_relative_to(project) else None

    @implements("COM-2983", "COM-2983.sync_agent_instructions", silent=True)
    def instruction_path(self, project: Path) -> Path | None:
        """Project-local coding-agent instruction file for this client, or None."""
        return project / self.instruction_file if self.instruction_file else None

    @implements("COM-2129", silent=True)
    def skills_path(self, project: Path) -> Path | None:
        """Project-local skills directory when this assistant needs a link to .agents/skills."""
        return project / self.skills_dir if self.skills_dir else None

    def detected(self) -> bool:
        if self.binary and shutil.which(self.binary):
            return True
        return bool(self.home_dir and self.home_dir().exists())


def _home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def _desktop_config() -> Path:
    if sys.platform == "darwin":
        return _home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform == "win32":
        return (
            Path(os.environ.get("APPDATA", _home()))
            / "Claude/claude_desktop_config.json"
        )
    return _home() / ".config/Claude/claude_desktop_config.json"


def _zed() -> Path:
    return _home() / ".config/zed/settings.json"


def _dsh_home() -> Path:
    return Path(os.environ.get("DSH_HOME") or (_home() / ".dsh"))


def _dsh_patch_path() -> Path:
    profile = os.environ.get("DSH_PROFILE") or "web"
    return _dsh_home() / "profiles" / profile / "cordis.patch.yml"


CLIENTS: dict[str, Client] = {
    c.name: c
    for c in (
        Client(
            "claude-code",
            "https://docs.claude.com/en/docs/claude-code/mcp",
            "2026-10-13",
            "json",
            lambda p: p / ".mcp.json",
            http="url",
            mandatory=True,
            binary="claude",
            instruction_file="CLAUDE.md",
            skills_dir=".claude/skills",
        ),
        Client(
            "claude-desktop",
            "https://modelcontextprotocol.io/quickstart/user",
            "2026-10-13",
            "json",
            lambda p: _desktop_config(),
            mandatory=True,
            home_dir=lambda: _desktop_config().parent,
        ),
        Client(
            "codex",
            "https://github.com/openai/codex/blob/main/docs/config.md",
            "2026-10-13",
            "toml",
            lambda p: _home() / ".codex/config.toml",
            key="mcp_servers",
            mandatory=True,
            binary="codex",
            instruction_file="AGENTS.md",
        ),
        Client(
            "gemini",
            "https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md",
            "2026-10-13",
            "json",
            lambda p: _home() / ".gemini/settings.json",
            http="httpUrl",
            mandatory=True,
            binary="gemini",
            instruction_file="GEMINI.md",
            skills_dir=".gemini/skills",
        ),
        Client(
            "cursor",
            "https://docs.cursor.com/context/model-context-protocol",
            "2026-10-13",
            "json",
            lambda p: p / ".cursor/mcp.json",
            http="url",
            binary="cursor",
            instruction_file="AGENTS.md",
            skills_dir=".cursor/skills",
        ),
        Client(
            "vscode",
            "https://code.visualstudio.com/docs/copilot/chat/mcp-servers",
            "2026-10-13",
            "json",
            lambda p: p / ".vscode/mcp.json",
            key="servers",
            http="url",
            binary="code",
            instruction_file=".github/copilot-instructions.md",
            skills_dir=".github/skills",
        ),
        Client(
            "windsurf",
            "https://docs.windsurf.com/windsurf/cascade/mcp",
            "2026-10-13",
            "json",
            lambda p: _home() / ".codeium/windsurf/mcp_config.json",
            http="serverUrl",
            home_dir=lambda: _home() / ".codeium/windsurf",
            instruction_file="AGENTS.md",
            skills_dir=".windsurf/skills",
        ),
        Client(
            "zed",
            "https://zed.dev/docs/ai/mcp",
            "2026-10-13",
            "json",
            lambda p: _zed(),
            key="context_servers",
            binary="zed",
            instruction_file="AGENTS.md",
        ),
        Client(
            "opencode",
            "https://opencode.ai/docs/mcp-servers/",
            "2026-10-13",
            "json",
            lambda p: p / "opencode.json",
            key="mcp",
            binary="opencode",
            instruction_file="AGENTS.md",
        ),
        Client(
            "jetbrains",
            "https://www.jetbrains.com/help/junie/model-context-protocol-mcp.html",
            "2026-10-13",
            "json",
            lambda p: p / ".junie/mcp/mcp.json",
            home_dir=lambda: _home() / ".junie",
            instruction_file=".junie/guidelines.md",
            skills_dir=".junie/skills",
        ),
        Client(
            "antigravity",
            "https://antigravity.google/docs/mcp",
            "2026-12-13",
            "json",
            lambda p: _home() / ".gemini/config/mcp_config.json",
            http="url",
            binary="agy",
            home_dir=lambda: _home() / ".gemini/config",
            instruction_file="AGENTS.md",
        ),
        Client(
            "deepseek-harness",
            "https://github.com/deepseek-ai/deepseek-harness",
            "2026-12-13",
            "yaml",
            lambda p: _dsh_patch_path(),
            key="insert",
            http="url",
            binary="dsh",
            home_dir=_dsh_home,
            instruction_file="AGENTS.md",
        ),
    )
}


def _dsh_yaml_block(entry: dict[str, Any], name: str) -> str:
    payload = [
        {
            "insert": [
                {
                    "id": name,
                    "name": "@deepseek-ai/dsh-mcp-client",
                    "config": {"serverName": name, **entry},
                }
            ]
        }
    ]
    return yaml.safe_dump(payload, sort_keys=False, default_flow_style=False)


def _dsh_extract_config(doc: Any, name: str) -> dict[str, Any] | None:
    if not isinstance(doc, list):
        return None
    for item in doc:
        if not isinstance(item, dict):
            continue
        insert_rows = item.get("insert")
        rows: list[Any] = insert_rows if isinstance(insert_rows, list) else [item]
        for row in rows:
            if isinstance(row, dict) and row.get("id") == name:
                cfg = row.get("config")
                return cfg if isinstance(cfg, dict) else {}
    return None


class _PatchInspectorLoader(yaml.SafeLoader):
    """SafeLoader that skips custom Cordis tags (e.g. ``!!js``) when inspecting YAML."""


_PatchInspectorLoader.add_multi_constructor("", lambda _loader, _suffix, _node: None)


def _dsh_safe_load(text: str) -> Any:
    return yaml.load(text, Loader=_PatchInspectorLoader)  # noqa: S506


def _dsh_yaml_spans(text: str, name: str) -> list[tuple[int, int]]:
    """Find top-level ``- insert:`` items managing ``name`` without altering foreign bytes."""
    starts = [m.start() for m in re.finditer(r"(?m)^-[ \t]", text)]
    spans: list[tuple[int, int]] = []
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(text)
        snippet = text[start:end]
        try:
            parsed = _dsh_safe_load(snippet)
        except yaml.YAMLError:
            continue
        if (
            isinstance(parsed, list)
            and len(parsed) == 1
            and isinstance(parsed[0], dict)
            and isinstance(parsed[0].get("insert"), list)
            and len(parsed[0]["insert"]) == 1
            and isinstance(parsed[0]["insert"][0], dict)
            and parsed[0]["insert"][0].get("id") == name
        ):
            spans.append((start, end))
    return spans


def _toml_block(entry: dict[str, Any], name: str) -> str:
    args = ", ".join(json.dumps(a) for a in entry["args"])
    return f"[mcp_servers.{name}]\ncommand = {json.dumps(entry['command'])}\nargs = [{args}]\n"


@implements("COM-1321.mcp_install_cmd", silent=True)
def _toml_spans(text: str, name: str) -> list[tuple[int, int]]:
    """Find our tables, including subtables, keeping foreign comments intact."""
    headers = list(
        re.finditer(r"^[ \t]*\[.*\][ \t]*(?:#[^\r\n]*)?(?:\r?\n|$)", text, re.MULTILINE)
    )
    spans = []
    for index, header in enumerate(headers):
        tables = tomllib.loads(header.group()).get("mcp_servers", {})
        if name not in tables:
            continue
        start = header.start()
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        # A comment above the next table belongs to that table, not ours.
        for line in reversed(text[header.end() : end].splitlines(keepends=True)):
            if line.strip() and not line.lstrip().startswith("#"):
                break
            end -= len(line)
        if start and text[:start].endswith("\n\n"):
            start -= 1
        spans.append((start, end))
    return spans


@implements("COM-1321.mcp_install_cmd", silent=True)
def _json_members(text: str, start: int) -> list[tuple[str, int, int, int]]:
    """Locate object members without reserializing foreign values."""
    decoder = json.JSONDecoder()
    members: list[tuple[str, int, int, int]] = []
    pos = start + 1
    while True:
        pos += len(text[pos:]) - len(text[pos:].lstrip())
        if text[pos] == "}":
            return members
        key_start = pos
        key, pos = decoder.raw_decode(text, pos)
        pos = text.index(":", pos) + 1
        pos += len(text[pos:]) - len(text[pos:].lstrip())
        value_start = pos
        _, pos = decoder.raw_decode(text, pos)
        members.append((key, key_start, value_start, pos))
        pos += len(text[pos:]) - len(text[pos:].lstrip())
        if text[pos] == ",":
            pos += 1


@implements("COM-1321.mcp_install_cmd", silent=True)
def _json_edit(text: str, start: int, name: str, value: str | None) -> str:
    """Splice only the named member, retaining all other bytes."""
    members = _json_members(text, start)
    for index, (key, key_start, value_start, end) in enumerate(members):
        if key != name:
            continue
        if value is not None:
            return text[:value_start] + value + text[end:]
        if index:
            key_start = members[index - 1][3]
        elif len(members) > 1:
            end = members[1][1]
        return text[:key_start] + text[end:]
    if value is None:
        return text
    pos = members[-1][3] if members else start + 1
    member = json.dumps(name) + ": " + value
    return text[:pos] + (", " if members else "") + member + text[pos:]


@implements("COM-1321", "COM-1321.mcp_install_cmd", silent=True)
def render(
    client: Client,
    current: str | None,
    entry: dict[str, Any] | None,
    name: str = SERVER_NAME,
) -> str | None:
    """New file text with only our entry set (``entry``) or removed (None).

    Returns None when the file should not exist for a removal.

    """
    if client.fmt == "yaml":
        if current is None and entry is None:
            return None
        text = current or ""
        doc = _dsh_safe_load(text) if text.strip() else []
        target_cfg = {"serverName": name, **entry} if entry is not None else None
        existing_cfg = _dsh_extract_config(doc, name)
        if existing_cfg == target_cfg and (entry is not None or existing_cfg is None):
            return current
        spans = _dsh_yaml_spans(text, name)
        if spans:
            for index in range(len(spans) - 1, -1, -1):
                start, end = spans[index]
                block = (
                    _dsh_yaml_block(entry, name)
                    if entry is not None and index == 0
                    else ""
                )
                text = text[:start] + block + text[end:]
            return text
        if existing_cfg is not None:
            raise ValueError(
                f"Expected standalone - insert block for {name}; file left unchanged"
            )
        if entry is None:
            return current
        if not text:
            return _dsh_yaml_block(entry, name)
        separator = "" if text.endswith("\n") else "\n"
        return text + separator + _dsh_yaml_block(entry, name)
    if client.fmt == "toml":
        text = current or ""
        servers = tomllib.loads(text).get(client.key, {})
        if servers.get(name) == entry and (entry is not None or name not in servers):
            return current
        spans = _toml_spans(text, name)
        if spans:
            for index in range(len(spans) - 1, -1, -1):
                start, end = spans[index]
                block = (
                    _toml_block(entry, name) if entry is not None and index == 0 else ""
                )
                text = text[:start] + block + text[end:]
            return text
        if name in servers:
            raise ValueError(f"Expected a TOML table for {name}; file left unchanged")
        if entry is None:
            return current
        separator = "\n" if not text or text.endswith("\n") else "\n\n"
        return text + (separator if text else "") + _toml_block(entry, name)
    cfg = json.loads(current) if current and current.strip() else {}
    section = cfg.get(client.key) or {}
    if (
        current is not None
        and section.get(name) == entry
        and (entry is not None or name not in section)
    ):
        return current  # nothing to change: keep foreign content byte for byte
    if current is None and entry is None:
        return None
    text = current if current and current.strip() else "{}\n"
    start = len(text) - len(text.lstrip())
    for key, _, value_start, _ in _json_members(text, start):
        if key == client.key and isinstance(cfg[key], dict):
            value = json.dumps(entry) if entry is not None else None
            return _json_edit(text, value_start, name, value)
    if entry is None:
        return current
    return _json_edit(text, start, client.key, json.dumps({name: entry}))
