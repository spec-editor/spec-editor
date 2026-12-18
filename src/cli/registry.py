"""Classification of the top-level CLI commands.


One registry: the default help, the all-commands help and the deprecation
pointer read it. Public commands are shown in the named groups of the
interactive menu (REQ-157), each with an example; operator commands are
hidden from the default help but stay callable; a redundant command points
to its replacement when called.
"""

from dataclasses import dataclass

from src.tracing import implements_module

implements_module(
    "COM-1776", "COM-2783", note="the suggested command parses as written."
)


PUBLIC = "public"
OPERATOR = "operator"
REDUNDANT = "redundant"

G_PROJECT = "Project"
G_AGENTS = "Agents"
G_SOURCES = "Sources"
G_INTEGRATION = "Export and integration"

# Menu groups, in display order.
GROUPS = (G_PROJECT, G_AGENTS, G_SOURCES, G_INTEGRATION)


@dataclass(frozen=True)
class CommandClass:
    kind: str
    group: str = ""  # public only
    example: str = ""  # public only
    replacement: str = ""  # redundant only


def _public(group: str, example: str) -> CommandClass:
    return CommandClass(PUBLIC, group=group, example=example)


_OPERATOR = CommandClass(OPERATOR)

COMMANDS: dict[str, CommandClass] = {
    "init": _public(G_PROJECT, "spec-editor init -p my-project --with-example"),
    "status": _public(G_PROJECT, "spec-editor status"),
    "validate": _public(G_PROJECT, "spec-editor validate"),
    "view": _public(G_PROJECT, "spec-editor view"),
    "ui": _public(G_PROJECT, "spec-editor ui"),
    "demo": _public(G_PROJECT, "spec-editor demo"),
    "update": _public(G_PROJECT, "spec-editor update"),
    "license": _public(G_PROJECT, "spec-editor license status"),
    "contribution": _public(G_PROJECT, "spec-editor contribution status"),
    "bonus": _public(G_PROJECT, "spec-editor bonus status"),
    "reengineer": _public(G_AGENTS, "spec-editor reengineer"),
    "agents": _public(G_AGENTS, "spec-editor agents start"),
    "questions": _public(G_AGENTS, "spec-editor questions list"),
    "source": _public(G_SOURCES, "spec-editor source add --file FILE"),
    "export": _public(G_INTEGRATION, "spec-editor export -f html"),
    "diff": _public(G_INTEGRATION, "spec-editor diff --run RUN_ID"),
    "impact": _public(G_INTEGRATION, "spec-editor impact --since HEAD~1"),
    "mcp": _public(G_INTEGRATION, "spec-editor mcp"),
    **dict.fromkeys(
        (
            "account",
            "build",
            "adaptation",
            "config",
            "context",
            "element",
            "gate",
            "log",
            "memory",
            "methodology",
            "migrate",
            "plugins",
            "profile",
            "propose-starting-kpis",
            "stats",
            "trace",
            "vscode",
        ),
        _OPERATOR,
    ),
}


def classify(name: str) -> CommandClass | None:
    """The class of a registered top-level command, including plugin commands."""
    return COMMANDS.get(name)
