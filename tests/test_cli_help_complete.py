"""Every CLI command, group and option carries a one-line description."""

import click

from src.main import cli
from src.tracing import implements_module

implements_module("COM-613")


def _core(cmd: click.Command) -> bool:
    """Plugin-contributed commands are covered by the plugin's own tests."""
    mod = getattr(cmd.callback, "__module__", "") or "src."
    return mod.startswith("src.")


def _walk(cmd: click.Command, path: str):
    if not cmd.hidden and _core(cmd):
        if not (cmd.help or "").strip():
            yield f"command {path}"
        for p in cmd.params:
            if (
                isinstance(p, click.Option)
                and not p.hidden
                and not (p.help or "").strip()
            ):
                yield f"option {path} {p.name}"
    if isinstance(cmd, click.Group):
        for name, sub in cmd.commands.items():
            yield from _walk(sub, f"{path} {name}")


def test_cli_help_complete():
    assert list(_walk(cli, "spec-editor")) == []
