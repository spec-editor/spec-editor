"""Interactive menu for ``spec-editor`` run without arguments in a TTY.


Built on prompt_toolkit; where cursor control is unavailable it falls back
to numbered prompts. Menu strings are English and live here with the other
CLI strings.
"""

import shlex
import subprocess
import sys
from dataclasses import dataclass

import click

from src.tracing import implements, implements_module

implements_module("REQ-157", "REQ-158")


M_TITLE = "Spec Editor"
M_NO_PROJECT = "No project detected. Create or open one:"
M_PROJECT = "Project: {path}"
M_HINT = "Arrows + Enter, 1-9 shortcut, Esc/q to leave"
M_PROMPT = "Number (empty to leave): "
M_COMMAND = "Command: {line}"
M_PRESS_ENTER = "Press Enter to return to the menu..."
M_HELP_LABEL = "Help"
M_SETTINGS_TEXT = "Accounts, models, slots, ports, promotion and gates"
M_SETTINGS_NO_PROJECT = "Settings need a project: run from a project directory."
M_SETTINGS_ROW = "{path} = {value}  ({origin})"
M_SETTINGS_NEW = "New value for {path} (empty to cancel): "
M_SETTINGS_APPLIED = "Saved to local.yaml; applied."
M_SETTINGS_RESTART = "Saved to local.yaml; takes effect after restart of: {process}."
M_SETTINGS_REFUSED = "Refused: {reason}"
M_SETTINGS_ACCOUNT = "{provider}: login, status, limits  [{login}; spec-editor account status; spec-editor account show]"
M_SETTINGS_MCP = (
    "{provider}: MCP setup  [spec-editor account setup ALIAS --provider {provider}]"
)
#: Headings of the Settings sub-menu groups (settings_model.GROUPS).
M_SETTINGS_GROUPS = {
    "ports": "UI and MCP ports",
    "models": "Model and effort per role",
    "slots": "Slots per role",
    "promotion": "Promotion interval",
    "gates": "Gate modes",
    "storage": "Storage and archive retention",
    "accounts": "Accounts per provider",
    "mcp": "MCP setup per provider",
}

#: Marker argv of the Settings entry: opens the sub-menu, runs no subprocess.
SETTINGS_ARGV = ("settings",)


@dataclass(frozen=True)
class MenuEntry:
    """One menu line: a label and the one public command it stands for."""

    label: str
    argv: tuple[str, ...]
    takes_terminal: bool = False  # the command takes over the terminal (UI)
    print_only: bool = False  # needs arguments: print the command line instead
    args_hint: str = ""  # argument form appended to the printed command line


# Common public commands (REQ-158); operator-only commands are absent.
_CORE_ENTRIES = (
    MenuEntry("Open the web UI", ("ui",), takes_terminal=True),
    MenuEntry("Project status", ("status",)),
    MenuEntry("Start the agents", ("agents", "start"), takes_terminal=True),
    MenuEntry("Stop / drain the agents (graceful)", ("agents", "stop")),
    MenuEntry(
        "Add a source",
        ("source", "add"),
        print_only=True,
        args_hint="(--file FILE | --text TEXT)",
    ),
    MenuEntry("Open questions", ("questions",)),
    MenuEntry("Validate the model", ("validate",)),
    MenuEntry("Initialize a project", ("init",), takes_terminal=True),
    MenuEntry("Account", ("account", "status")),
    MenuEntry("Settings", SETTINGS_ARGV),
    MenuEntry(M_HELP_LABEL, ("--help",)),
)


def command_text(root: click.Group, argv: tuple[str, ...]) -> str:
    """The first help line of the command ``argv`` resolves to ('' if unknown)."""
    ctx = click.Context(root)
    cmd: click.Command = root
    for name in argv:
        if name.startswith("-"):
            return (root.help or "").strip().splitlines()[0] if root.help else ""
        if not isinstance(cmd, click.Group):
            return ""
        sub = cmd.get_command(ctx, name)
        if sub is None:
            return ""
        cmd = sub
    return (cmd.help or "").strip().splitlines()[0] if cmd.help else ""


def build_entries(root: click.Group) -> list[tuple[MenuEntry, str]]:
    """Registry of (entry, command text): core entries plus plugin entries."""
    from src.cli.registry import GROUPS, PUBLIC, classify

    entries = list(_CORE_ENTRIES)
    from src.hooks import get_plugins

    for plugin in get_plugins():
        try:
            for item in plugin.register_cli_menu_entries():
                entries.append(
                    MenuEntry(
                        item["label"],
                        tuple(item["argv"]),
                        bool(item.get("takes_terminal")),
                        bool(item.get("print_only")),
                        str(item.get("args_hint", "")),
                    )
                )
        except Exception:
            pass
    out = []
    for e in entries:
        if e.argv == SETTINGS_ARGV:
            out.append((e, M_SETTINGS_TEXT))
            continue
        if e.argv != ("--help",):
            spec = classify(e.argv[0])
            if spec is None or spec.kind != PUBLIC:
                continue
        text = command_text(root, e.argv)
        if text or e.argv == ("--help",):
            out.append((e, text))
    return sorted(
        out,
        key=lambda item: (
            GROUPS.index(classify(item[0].argv[0]).group)  # type: ignore[union-attr]
            if item[0].argv not in (("--help",), SETTINGS_ARGV)
            else len(GROUPS)
        ),
    )


def command_line(entry: MenuEntry) -> str:
    if entry.argv == SETTINGS_ARGV:
        return "spec-editor  (menu: Settings)"
    line = shlex.join(["spec-editor", *entry.argv])
    return f"{line} {entry.args_hint}" if entry.args_hint else line


def entry_text(entry: MenuEntry, text: str) -> str:
    """The menu line: label, command text and the exact command line (REQ-158)."""
    label = f"{entry.label} — {text}" if text else entry.label
    return f"{label}  [{command_line(entry)}]"


def menu_items(entries: list[tuple[MenuEntry, str]]) -> list[str]:
    """Add the help registry's group headings without consuming a shortcut."""
    from src.cli.registry import classify

    items = []
    previous = None
    for entry, text in entries:
        spec = classify(entry.argv[0]) if entry.argv != SETTINGS_ARGV else None
        group = spec.group if spec else "Help"
        heading = f"{group}:\n" if group != previous else ""
        items.append(heading + entry_text(entry, text))
        previous = group
    return items


def _numbered_item(index: int, text: str) -> str:
    heading, separator, label = text.rpartition("\n")
    return f"{heading}\n{index:>2}. {label}" if separator else f"{index:>2}. {text}"


def _choose_pt(items: list[str], header: str) -> int | None:
    """Arrow/Enter/number/Esc/q selection; index or None. Raises if no cursor control."""
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    state = {"i": 0}
    kb = KeyBindings()

    @kb.add("up")
    def _up(event):
        state["i"] = (state["i"] - 1) % len(items)

    @kb.add("down")
    def _down(event):
        state["i"] = (state["i"] + 1) % len(items)

    @kb.add("enter")
    def _enter(event):
        event.app.exit(result=state["i"])

    @kb.add("escape", eager=True)
    @kb.add("q")
    def _quit(event):
        event.app.exit(result=None)

    for n in range(1, min(len(items), 9) + 1):

        @kb.add(str(n))
        def _num(event, n=n):
            event.app.exit(result=n - 1)

    def render():
        lines = [("bold", f"{header}\n"), ("class:hint", f"{M_HINT}\n\n")]
        for idx, text in enumerate(items):
            style = "reverse" if idx == state["i"] else ""
            lines.append((style, _numbered_item(idx + 1, text) + "\n"))
        return lines

    app: Application[None] = Application(
        layout=Layout(Window(FormattedTextControl(render))),
        key_bindings=kb,
        full_screen=False,
    )
    return app.run()


def _choose_numbered(items: list[str], header: str) -> int | None:
    click.echo(header)
    for idx, text in enumerate(items, 1):
        click.echo(_numbered_item(idx, text))
    while True:
        raw = click.prompt(M_PROMPT, default="", show_default=False).strip().lower()
        if raw in ("", "q"):
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return int(raw) - 1


def choose(items: list[str], header: str) -> int | None:
    if sys.platform == "win32":  # numbered prompts on Windows terminals (REQ-157)
        return _choose_numbered(items, header)
    try:
        return _choose_pt(items, header)
    except Exception:
        return _choose_numbered(items, header)


def is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def settings_items(rows: list[dict]) -> list[str]:
    """Sub-menu lines: setting rows, then account and MCP setup rows per
    provider, each group opened by its heading (COM-2552.open_settings_menu)."""
    from src.config.settings_model import PROVIDERS

    lines = [(r["group"], M_SETTINGS_ROW.format(**r)) for r in rows]
    from src.providers.subscriptions import get_subscription_adapter

    for p in PROVIDERS:
        adapter = get_subscription_adapter(p)
        login = (
            adapter.login_hint
            if adapter is not None and adapter.login_hint
            else f"spec-editor account setup ALIAS --provider {p}"
        )
        lines.append(("accounts", M_SETTINGS_ACCOUNT.format(provider=p, login=login)))
    lines += [("mcp", M_SETTINGS_MCP.format(provider=p)) for p in PROVIDERS]
    items, previous = [], None
    for group, line in lines:
        heading = f"{M_SETTINGS_GROUPS[group]}:\n" if group != previous else ""
        items.append(heading + line)
        previous = group
    return items


@implements("COM-2552.open_settings_menu")
def settings_menu(project: str | None) -> None:
    """Settings sub-menu: values with origin; validated writes to local.yaml.


    Groups: ports, model and effort per role, slots per role, promotion
    interval, gate modes, accounts and MCP setup per provider.
    """
    from src.config.settings_model import (
        SettingRefusedError,
        apply_setting,
        list_settings,
    )

    if not project:
        click.echo(M_SETTINGS_NO_PROJECT)
        return
    while True:
        rows = list_settings(project)
        items = settings_items(rows)
        choice = choose(items, "Settings")
        if choice is None:
            return
        if choice >= len(rows):  # account / MCP setup: print the commands
            click.echo(items[choice].rpartition("\n")[2])
            continue
        path = rows[choice]["path"]
        raw = click.prompt(
            M_SETTINGS_NEW.format(path=path), default="", show_default=False
        ).strip()
        if not raw:
            continue
        try:
            out = apply_setting(project, path, raw)
        except SettingRefusedError as exc:
            click.echo(M_SETTINGS_REFUSED.format(reason=exc))
            continue
        click.echo(
            M_SETTINGS_APPLIED
            if out["applied"]
            else M_SETTINGS_RESTART.format(process=out["restart"])
        )


def run_menu(root: click.Group, project: str | None) -> None:
    """Show the menu until the user leaves; run or print the chosen command."""
    header = M_PROJECT.format(path=project) if project else M_NO_PROJECT
    header = f"{M_TITLE}\n{header}"
    entries = build_entries(root)
    items = menu_items(entries)
    while True:
        choice = choose(items, header)
        if choice is None:
            return
        entry = entries[choice][0]
        line = command_line(entry)
        if entry.argv == SETTINGS_ARGV:
            settings_menu(project)
        elif entry.argv == ("--help",):
            click.echo(root.get_help(click.Context(root, info_name="spec-editor")))
        elif entry.print_only:
            click.echo(M_COMMAND.format(line=line))
        else:
            argv = [sys.executable, "-m", "src", *entry.argv]
            subprocess.run(argv, check=False)
            if entry.takes_terminal:
                return
        click.prompt(M_PRESS_ENTER, default="", show_default=False)
