"""docs/MCP-TOOLS.md against the MCP tool registry."""

import collections
import re
from pathlib import Path
from types import SimpleNamespace

from src.agents.tools import get_tool_definitions
from src.mcp.server import MCPHandler
from src.tracing import implements_module, verifies

implements_module("COM-2029")


_DOC = Path(__file__).resolve().parent.parent / "docs" / "MCP-TOOLS.md"

_REMOVED_TOOL_NAMES = (
    "generate_local_diagram",
    "ask_question",
    "sync_external_channels",
    "gates_pending",
)

_ROOT = Path(__file__).resolve().parent.parent


def _caller_text() -> str:
    """Source of the current callers: the server, agents, CLI and tests."""
    parts = []
    for sub in ("src", "tests"):
        for f in (_ROOT / sub).rglob("*.py"):
            if f.name != Path(__file__).name:
                parts.append(f.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(parts)


def _unused_optional_fields(schemas: list[dict], callers: str) -> list[str]:
    """Optional fields that no current caller sends, decided by structure."""
    out = []
    for s in schemas:
        schema = s.get("inputSchema") or {}
        required = set(schema.get("required") or [])
        for field in schema.get("properties") or {}:
            if field in required:
                continue
            if not re.search(
                rf"[\"']{re.escape(field)}[\"']|\b{re.escape(field)}\s*=", callers
            ):
                out.append(f"{s['name']}.{field}")
    return out


def _alias_problems(
    schemas: list[dict], documented: list[str], callers: str
) -> list[str]:
    """Removed names registered or listed, and unsent optional fields; never words."""
    problems = []
    registered = sorted({s["name"] for s in schemas}.intersection(_REMOVED_TOOL_NAMES))
    if registered:
        problems.append(f"removed tool names registered: {registered}")
    listed = sorted(set(documented).intersection(_REMOVED_TOOL_NAMES))
    if listed:
        problems.append(f"removed tool names in docs/MCP-TOOLS.md: {listed}")
    unused = _unused_optional_fields(schemas, callers)
    if unused:
        problems.append(f"optional fields no current caller sends: {unused}")
    return problems


def _documented_tool_lines(text: str) -> list[str]:
    """Tool names of the «- `name` — purpose» lines of the file."""
    return re.findall(r"^- `([^`]+)` — \S", text, flags=re.MULTILINE)


def _registry_problems(registered: list[str], documented: list[str]) -> list[str]:
    problems = []
    for label, names in (("registered", registered), ("documented", documented)):
        dup = sorted(n for n, c in collections.Counter(names).items() if c > 1)
        if dup:
            problems.append(f"duplicate {label} names: {dup}")
    missing = sorted(set(registered) - set(documented))
    if missing:
        problems.append(f"registered but not in docs/MCP-TOOLS.md: {missing}")
    extra = sorted(set(documented) - set(registered))
    if extra:
        problems.append(f"in docs/MCP-TOOLS.md but not registered: {extra}")
    return problems


def _schemas(monkeypatch) -> list[dict]:
    import src.hooks as hooks

    monkeypatch.setattr(hooks, "get_plugins", lambda: [])
    return MCPHandler._build_schemas(SimpleNamespace(_writable=True, _client_name=""))


@verifies("COM-2029", note="registry and docs list the same tools, once each.")
def test_docs_match_registry(monkeypatch):
    """"""
    definitions = [t.name for t in get_tool_definitions(writable=True)]
    assert _registry_problems(definitions, definitions) == []
    registered = definitions + [
        s["name"] for s in _schemas(monkeypatch) if s["name"] not in definitions
    ]
    documented = _documented_tool_lines(_DOC.read_text(encoding="utf-8"))
    assert _registry_problems(registered, documented) == []


@verifies("COM-2029", note="each defect kind fails the check.")
def test_docs_match_registry_detects_defects():
    """"""
    assert _registry_problems(["a", "b"], ["a", "b"]) == []
    assert any(
        "duplicate registered" in p for p in _registry_problems(["a", "a"], ["a"])
    )
    assert any("not in docs" in p for p in _registry_problems(["a", "b"], ["a"]))
    assert any("not registered" in p for p in _registry_problems(["a"], ["a", "b"]))


@verifies("COM-2029", note="no removed tool name, no compat-only input field.")
def test_docs_no_compat_alias(monkeypatch):
    """"""
    documented = _documented_tool_lines(_DOC.read_text(encoding="utf-8"))
    assert _alias_problems(_schemas(monkeypatch), documented, _caller_text()) == []


@verifies("COM-2029", note="removal wording never fails the check, structure does.")
def test_alias_check_ignores_removal_wording():
    """"""
    worded = [
        {
            "name": "legacy_alias_cleanup",
            "description": "The compat alias was removed; backward compatibility is refused.",
            "inputSchema": {
                "properties": {
                    "alias_removed": {
                        "description": "legacy alias refused, no compat or fallback kept"
                    }
                },
            },
        }
    ]
    callers = '{"alias_removed": 1}'
    assert _alias_problems(worded, ["legacy_alias_cleanup"], callers) == []
    removed = [{"name": _REMOVED_TOOL_NAMES[0], "inputSchema": {}}]
    assert any("registered" in p for p in _alias_problems(removed, [], callers))
    assert any(
        "in docs" in p for p in _alias_problems([], [_REMOVED_TOOL_NAMES[0]], callers)
    )
    assert _alias_problems(worded, [], "nothing") == [
        "optional fields no current caller sends: ['legacy_alias_cleanup.alias_removed']"
    ]
