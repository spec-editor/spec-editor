"""CI check: every `spec-editor ...` command printed by init/status or written in README resolves."""

import re
from pathlib import Path

import click

from src.cli.commands import cli
from src.tracing import implements_module

implements_module("COM-1349", "COM-1350")


ROOT = Path(__file__).resolve().parents[2]
SOURCES = [
    ROOT / "src/cli/commands_init.py",
    ROOT / "src/cli/commands_core.py",
    ROOT / "README.md",
]
# Longest-prefix command words; stops at options, placeholders and punctuation.
# Only invocations: at line start, after a quote/backtick, "&& ", "$ " or ": " (not prose).
_CMD = re.compile(r"(?:^\s*|[`']|&&|\$ |: )spec-editor((?: [a-z][a-z0-9_-]*)+)", re.M)


def _resolves(words: list[str]) -> bool:
    """True when the leading words walk the click tree down to a command."""
    cmd: click.Command = cli
    ctx = click.Context(cli)
    for w in words:
        if not isinstance(cmd, click.Group):
            return True  # remaining words are arguments
        nxt = cmd.get_command(ctx, w)
        if nxt is None:
            return False
        cmd = nxt
    return True


def test_printed_commands_registered():
    bad = []
    for src in SOURCES:
        for m in _CMD.finditer(src.read_text(encoding="utf-8")):
            words = m.group(1).split()
            if not _resolves(words):
                bad.append(f"{src.name}: spec-editor {' '.join(words)}")
    assert not bad, sorted(set(bad))
