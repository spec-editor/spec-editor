"""Every spec-editor command line in the e2e scenarios names only options the CLI has.

Scenarios skipped without a live provider are checked too: the lines are read from the source.


"""

import re
from pathlib import Path

import click

from src.main import cli
from src.tracing import implements_module

implements_module("COM-2019")


E2E_DIR = Path(__file__).resolve().parent.parent / "packages" / "e2e"
# spec-editor argument arrays: specEditor(dir, [..]), spawn*(cli, [..]) and spawn*(pythonBin(), ["-m", "src.main", ..]).
CALL = re.compile(
    r"(?:specEditor\(\s*[^,\[\]()]+(?:\([^()]*\))?\s*,|spawn(?:Sync)?\(\s*(?:cli|pythonBin\(\))\s*,)\s*\[([^\]]*)\]"
)
STRING = re.compile(r'"([^"\n]*)"')


def command_lines() -> list[tuple[str, list[str]]]:
    lines = []
    files = [
        *E2E_DIR.glob("tests/*.ts"),
        *E2E_DIR.glob("demos/*.ts"),
        *E2E_DIR.glob("*.ts"),
    ]
    for ts in sorted(files):
        for m in CALL.finditer(ts.read_text(encoding="utf-8")):
            args = STRING.findall(m.group(1))
            if args[:2] == ["-m", "src.main"]:
                args = args[2:]
            # `-c` and `-m other` arrays are not spec-editor command lines
            if args and not args[0].startswith("-"):
                lines.append((ts.name, args))
    return lines


def unknown_options(args: list[str]) -> list[str]:
    """Options in ARGS that the resolved command (and the groups above it) do not declare."""
    cmd: click.Command = cli
    known = {"--help"}
    for word in args:
        if (
            word.startswith("-")
            or not isinstance(cmd, click.Group)
            or word not in cmd.commands
        ):
            break
        known |= {o for p in cmd.params for o in p.opts + p.secondary_opts}
        cmd = cmd.commands[word]
    known |= {o for p in cmd.params for o in p.opts + p.secondary_opts}
    return [
        a.split("=")[0]
        for a in args
        if a.startswith("-") and a.split("=")[0] not in known
    ]


def test_existing_project_scenarios_are_checked():
    names = {name for name, _ in command_lines()}
    assert "existing-project-with-plugin.spec.ts" in names


def test_e2e_commands_use_only_existing_options():
    bad = [
        f"{name}: spec-editor {' '.join(args)} -> {unknown}"
        for name, args in command_lines()
        if (unknown := unknown_options(args))
    ]
    assert not bad, "\n".join(bad)


def test_unknown_option_fails_the_check():
    assert unknown_options(["reengineer", "src", "--run"]) == ["--run"]
    assert unknown_options(["reengineer", "src", "-p", "x", "--json"]) == []
