"""Every `spec-editor ...` command printed by init, status and README is registered."""

import re
from pathlib import Path

from src.cli.commands import cli
from src.tracing import implements_module

implements_module("COM-1351")


ROOT = Path(__file__).resolve().parent.parent
SOURCES = [
    ROOT / "src/cli/commands_init.py",
    ROOT / "src/cli/commands_core.py",
    ROOT / "README.md",
]
# commands appear in backticks, add_row("spec-editor ...") cells or "spec-editor ui →" lines
_CMD = re.compile(r"(?:`|add_row\(\"|Web interface: )spec-editor((?: [a-z][a-z-]*)+)")


def test_printed_commands_registered():
    bad = []
    for src in SOURCES:
        for m in _CMD.finditer(src.read_text()):
            words = m.group(1).split()
            if words[0] not in cli.commands:
                bad.append((src.name, m.group(0)))
    assert not bad, bad
