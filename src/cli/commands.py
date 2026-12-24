"""CLI commands for spec-editor."""

from collections.abc import Mapping
from pathlib import Path

import click
from rich.console import Console

from src.config import get_logger
from src.config._data_path import data_path
from src.tracing import implements, implements_module

implements_module("COM-1452")


logger = get_logger(__name__)
console = Console()

_BUILTIN_METHODOLOGIES = data_path("methodologies")

_README_TEMPLATE = """\
# Project Description

Describe the target system for which requirements are being developed.

## Purpose

## Key Features

## Users and Roles

## Constraints
"""

_EXAMPLE_TEMPLATE = """\
# Online Bookstore — Requirements

A web application for selling books online. Customers browse a catalog,
add items to cart, and complete purchases with credit card payment.

## Purpose
Replace the existing spreadsheet-based order system with a self-service
web store for retail customers.

## Key Features
- Book catalog with search by title, author, and category
- Shopping cart with quantity management
- Checkout: shipping address, credit card payment, order confirmation
- User accounts: registration, login, order history
- Admin dashboard: inventory management, order processing, discount codes

## Users and Roles
- **Customer** — browses books, places orders, manages account
- **Admin** — manages inventory, processes orders, creates discount codes
- **Guest** — can browse and add to cart, must register at checkout

## Constraints
- Page load time < 2 seconds under normal load
- Support 1000 concurrent users during peak hours
- PCI-DSS compliance for credit card payments
- GDPR compliance for user data (export, deletion)
- Inventory must not oversell (concurrent checkout safety)
"""


def _get_version() -> str:
    """Get the installed spec-editor version from package metadata."""
    try:
        from importlib.metadata import version

        return version("spec-editor")
    except Exception:
        return "unknown"


def _requested_cli_log_level() -> int:
    """Return the stdlib logging level for CLI runs.

    Defaults to WARNING so product debug lines stay out of stdout and
    stderr during normal CLI startup unless debug diagnostics are
    explicitly requested via ``SPEC_EDITOR_DEBUG``,
    ``SPEC_EDITOR_LOG_LEVEL``, or ``SPEC_EDITOR__LOG_LEVEL``.
    """
    import logging
    import os

    if os.environ.get("SPEC_EDITOR_DEBUG", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return logging.DEBUG
    raw = (
        os.environ.get("SPEC_EDITOR_LOG_LEVEL")
        or os.environ.get("SPEC_EDITOR__LOG_LEVEL")
        or ""
    ).strip()
    if raw:
        candidate = getattr(logging, raw.upper(), None)
        if isinstance(candidate, int):
            return candidate
    return logging.WARNING


@implements("COM-2982", "COM-2982.suppress_cli_debug_logs", silent=True)
def suppress_cli_debug_logs() -> None:
    """Configure CLI logging so product debug lines stay out of console output.

    Without explicit structlog configuration on the plain CLI path,
    structlog falls back to its default ``PrintLoggerFactory``, which
    writes every call (including ``logger.debug(...)``) straight to stdout.
    Routing structlog through stdlib logging on stderr at WARNING by
    default keeps product debug lines out of both stdout and stderr
    unless debug diagnostics are explicitly requested.
    """
    import logging
    import sys

    import structlog

    from src.utils.log_signature import stamp_signature

    level = _requested_cli_log_level()
    for handler in logging.root.handlers[:]:
        logging.root.removeHandler(handler)
    logging.basicConfig(stream=sys.stderr, level=level, format="%(message)s")

    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            stamp_signature,  # COM-956
            structlog.dev.ConsoleRenderer(colors=False),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


def _is_initialized_project(candidate: Path) -> bool:
    """True when ``candidate`` is already an initialized spec-editor project."""
    from src.config.engine import resolve_project_path

    return (
        resolve_project_path(candidate) is not None
        or (candidate / "local.yaml").is_file()
        or (candidate / "project.yaml").is_file()
        or (candidate / "journal").is_dir()
    )


@implements("COM-600", note="the dispatcher takes the project from FOLDER or -p.")
def _named_project(
    ctx: click.Context, commands: Mapping[str, click.Command], args: list[str]
) -> Path | None:
    """The project directory the command line names, before dispatch.

    Walks from the top-level command down to the verb, parsing each level
    without running callbacks. The innermost -p/--path (or ``init FOLDER``)
    wins; a command with a path option but no value means the current
    directory. None when no command on the way takes a project. Only already
    registered commands are looked up, so no plugin is loaded from here.
    """
    takes_project = False
    named = None
    while args:
        command = commands.get(args[0])
        if command is None:
            head = args[: args.index("--")] if "--" in args else args
            if "--dry-run" in head:
                ctx.meta["dry_run"] = True
            break
        sub = command.context_class(
            command,
            info_name=args[0],
            parent=ctx,
            **{**command.context_settings, "resilient_parsing": True},
        )
        values, args, _ = command.make_parser(sub).parse_args(list(args[1:]))
        if values.get("dry_run"):
            # Dry-run commands must not bind the target path or create runtime/op_events.db.
            ctx.meta["dry_run"] = True
            if command.name == "init":
                ctx.meta["init_dry_run"] = True
        params = [
            param
            for param in command.params
            # demo's -p is its "output" directory, deleted and rebuilt by the
            # command, so nothing may be bound there.
            if ("--path" in param.opts and param.name != "output")
            or (command.name == "init" and param.name == "folder")
        ]
        takes_project = takes_project or bool(params)
        # FOLDER is declared before -p, so it wins when both are given: the
        # command then rejects the pair and the -p directory stays untouched.
        for param in params:
            value = values.get(param.name)
            # A path the command itself will reject must not be bound.
            if isinstance(value, str) and not (
                getattr(param.type, "exists", False) and not Path(value).exists()
            ):
                named = value
                break
        if not isinstance(command, click.Group):
            break
        commands, ctx = command.commands, sub
    return Path(named or ".").resolve() if takes_project else None


@implements("COM-637", "COM-638", "COM-639")
class _PluginCommandsGroup(click.Group):
    """Root group that registers plugin-owned commands on first lookup.


    Plugin discovery runs when the CLI resolves a command, never when the
    module is imported: importing the core (``src.main``) must not load
    the plugin package; without a plugin the group simply has no extra
    commands.
    """

    _plugins_registered = False
    #: The project of the subcommand that ran; empty until one is dispatched.
    _ran_in: tuple[Path | None, ...] = ()

    @implements("COM-2875", "COM-3078")
    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except Exception as exc:
            report_provider_unavailable(exc, self)
            if not isinstance(
                exc, (click.ClickException, click.Abort, click.exceptions.Exit)
            ) and not ctx.meta.get("dry_run"):
                project = (
                    ctx.meta.get("explicit_project")
                    or (
                        ctx.obj.get("project_path")
                        if isinstance(ctx.obj, dict)
                        else None
                    )
                    or (self._ran_in[0] if self._ran_in else None)
                )
                if project is not None and Path(project).is_dir():
                    from src.journal.error_signature import capture_error_signature

                    capture_error_signature(project, exc)
            raise

    @implements("COM-2852", "COM-2926")
    def main(self, args=None, *rest, **kwargs):
        """Run the command line, then the update notice after all its output."""
        import sys

        suppress_cli_debug_logs()
        argv = list(sys.argv[1:] if args is None else args)
        self._ran_in = ()
        try:
            return super().main(args, *rest, **kwargs)
        finally:
            try:
                # The bare menu runs each command in its own process, which notifies.
                if self._ran_in:
                    from src.cli.update_notice import print_update_notice

                    print_update_notice(argv, self._ran_in[0])
            finally:
                flush_cli_op_events()

    def _register_plugin_commands(self) -> None:
        if self._plugins_registered:
            return
        self._plugins_registered = True
        # Plugin-owned CLI commands — discovered via hooks; see docs/PLUGINS.md.
        from src.hooks import get_plugins

        for plugin in get_plugins():
            try:
                plugin.register_cli_commands(self)
            except Exception:
                logger.warning("plugin_cli_commands_failed", exc_info=True)

    @implements("COM-1052", note="the plugin's `stats push` / `stats pull`")
    def add_command(self, cmd, name=None):
        """A group registered under an existing group's name joins it.


        join core's `stats` group instead of replacing `stats tools`.
        """
        from src.cli.registry import COMMANDS, OPERATOR, CommandClass

        command_name = name or cmd.name
        COMMANDS.setdefault(command_name, CommandClass(OPERATOR))
        existing = self.commands.get(command_name)
        if (
            isinstance(existing, click.Group)
            and isinstance(cmd, click.Group)
            and existing is not cmd
        ):
            for sub in cmd.commands.values():
                existing.add_command(sub)
            return
        super().add_command(cmd, name)

    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        """Help reads the classification registry (COM-1776).

        Public commands appear in the menu's named groups with an example;
        operator and redundant ones only under --all-commands.
        """
        from src.cli.registry import COMMANDS, GROUPS, OPERATOR, PUBLIC, REDUNDANT

        show_all = ctx.meta.get("all_commands", False)
        sections: dict[str, list[tuple[str, str]]] = {}
        for name in self.list_commands(ctx):
            cmd = self.get_command(ctx, name)
            if cmd is None or (cmd.hidden and not show_all):
                continue
            spec = COMMANDS.get(name)
            assert spec is not None
            short = cmd.get_short_help_str(limit=formatter.width)
            if spec.kind == PUBLIC:
                title = spec.group
                short = f"{short}  e.g. {spec.example}"
            elif not show_all:
                continue
            elif spec.kind == OPERATOR:
                title = "Operator commands"
            else:
                assert spec.kind == REDUNDANT
                title = "Deprecated commands"
                short = f"{short}  Deprecated: use {spec.replacement}"
            sections.setdefault(title, []).append((name, short))
        order = [*GROUPS, "Operator commands", "Deprecated commands"]
        with formatter.section("Commands"):
            for title in order:
                if title in sections:
                    formatter.write_text(f"{title}:")
                    with formatter.indentation():
                        formatter.write_dl(sections[title])

    def list_commands(self, ctx):
        self._register_plugin_commands()
        return super().list_commands(ctx)

    def get_command(self, ctx, cmd_name):
        self._register_plugin_commands()
        return super().get_command(ctx, cmd_name)

    def resolve_command(self, ctx, args):
        # Plugin discovery itself may trace. Parse a built-in command's
        # project option before get_command() can load a plugin from cwd.
        head = args[: args.index("--")] if "--" in args else args
        if "--json" in head:
            ctx.meta["json_output"] = True
        candidate = _named_project(ctx, self.commands, args)
        if candidate is not None:
            import os

            from src.config.engine import resolve_project_path
            from src.tracing import bind_from_args_or_env

            resolved = resolve_project_path(candidate)
            project = resolved or candidate
            ctx.meta["explicit_project"] = project
            sub_name = next((a for a in head if not a.startswith("-")), "")
            if not ctx.meta.get("dry_run") and (
                sub_name not in {"init", "reengineer"}
                or _is_initialized_project(project)
            ):
                bind_from_args_or_env(project, os.environ)
        name, command, remaining = super().resolve_command(ctx, args)
        from src.cli.registry import REDUNDANT, classify

        spec = classify(name or "")
        if (
            spec is not None
            and spec.kind == REDUNDANT
            and not ctx.meta.get("json_output")
        ):
            click.echo(
                f"'{name}' is deprecated; use `{spec.replacement}` instead.", err=True
            )
        return name, command, remaining


@implements("COM-2875")
def format_provider_unavailable(exc: BaseException) -> str | None:
    """One-line message for an unavailable provider/pool error, else ``None``."""
    from src.providers.factory import NoPoolAccountError

    limited = getattr(exc, "limited", None)
    format_message = getattr(exc, "format_message", None)
    if (
        isinstance(exc, NoPoolAccountError)
        and isinstance(exc, click.ClickException)
        and callable(format_message)
    ):
        message = str(format_message())  # the preflight's own line (COM-2730)
    elif isinstance(exc, NoPoolAccountError):
        message = (
            "No account is usable; add one with "
            "spec-editor account setup ALIAS --provider claude-code"
        )
    elif limited is not None:
        message = (
            f"Account {limited.account_id}: {limited.reason}; "
            f"resets at {limited.reset_at.isoformat()}"
        )
    else:
        return None
    return " ".join(message.split())


@implements("COM-2875")
def report_provider_unavailable(exc: Exception, root: _PluginCommandsGroup) -> None:
    message = format_provider_unavailable(exc)
    if message is None:
        return
    root._ran_in = ()
    raise click.ClickException(message) from None


@implements("COM-2926", "COM-2926.flush_cli_op_events", silent=True)
def flush_cli_op_events() -> None:
    """Flush queued operation events and stop the writer before shutdown."""
    from src.tracing import stop_event_writer

    stop_event_writer()


def _print_all_commands(ctx, value: bool) -> None:
    """--all-commands: print the help with operator and deprecated commands."""
    if not value or ctx.resilient_parsing:
        return
    ctx.meta["all_commands"] = True
    click.echo(ctx.get_help())
    ctx.exit(0)


@click.group(cls=_PluginCommandsGroup, invoke_without_command=True)
@click.version_option(version=_get_version(), prog_name="spec-editor")
@click.option(
    "--no-menu", is_flag=True, help="Print the usage text instead of opening the menu"
)
@click.option(
    "--all-commands",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=lambda ctx, param, value: _print_all_commands(ctx, value),
    help="List every command, including operator and deprecated ones",
)
@click.pass_context
@implements(
    "MOD-005",
    "COM-1371",
    "COM-1537",
    note="bind the process project before any subcommand's",
)
@implements("REQ-157")
@implements("COM-1776")
def cli(ctx, no_menu):
    """Spec Editor — AI agents for requirements development.

    \f
    Prints a "Project: <path>" (or "No project detected") preamble line
    before every subcommand runs — suppressed when ``--json`` appears
    anywhere in the invoked command line (so ``--json`` output stays
    parseable without slicing), for the ``mcp`` command (COM-2812) or when
    the ``SPEC_EDITOR_QUIET`` environment variable is set to ``"1"``.
    Logging is configured on startup for all CLI commands via
    ``suppress_cli_debug_logs`` so product debug lines stay out of stdout
    and stderr unless debug diagnostics are explicitly requested.
    """
    import os
    import sys

    from rich.console import Console

    from src.config.engine import resolve_project_path

    suppress_cli_debug_logs()

    if ctx.invoked_subcommand is None:
        # REQ-157: bare `spec-editor` opens the menu in a TTY, else the usage text.
        from src.cli import menu

        if no_menu or not menu.is_interactive():
            click.echo(ctx.get_help())
            ctx.exit(0)
        for candidate in [Path.cwd(), Path.cwd().parent, Path.cwd().parent.parent]:
            found = resolve_project_path(candidate)
            if found is not None or (candidate / "local.yaml").exists():
                menu.run_menu(
                    ctx.command, str(found if found is not None else candidate)
                )
                ctx.exit(0)
        menu.run_menu(ctx.command, None)
        ctx.exit(0)

    # COM-2812: the stdio MCP command's stdout carries only JSON-RPC, so ``mcp``
    # gets no preamble and its log output goes to stderr from the start.
    quiet = (
        ctx.invoked_subcommand == "mcp"
        or "--json" in sys.argv
        or bool(ctx.meta.get("json_output"))
        or os.environ.get("SPEC_EDITOR_QUIET") == "1"
    )

    cwd = Path.cwd()
    project = None
    # Auto-detect: check current dir, then parent, then grandparent
    # Also check spec-editor subfolder at each level
    for candidate in [cwd, cwd.parent, cwd.parent.parent]:
        resolved = resolve_project_path(candidate)
        if resolved is not None or (candidate / "local.yaml").exists():
            project = resolved if resolved is not None else candidate
            break

    if "explicit_project" in ctx.meta:
        project = ctx.meta["explicit_project"]

    ctx.ensure_object(dict)
    ctx.obj["project_path"] = str(project) if project else None
    if isinstance(ctx.command, _PluginCommandsGroup):
        ctx.command._ran_in = (project,)

    # first traced call.
    from src.tracing import PROCESS_PROJECT_ENV, bind_from_args_or_env

    bind_to = project
    env_project = (
        Path(os.environ[PROCESS_PROJECT_ENV]).resolve()
        if bind_to is None and os.environ.get(PROCESS_PROJECT_ENV)
        else None
    )
    target_to_bind = bind_to if bind_to is not None else env_project
    if (
        not ctx.meta.get("dry_run")
        and not ctx.meta.get("init_dry_run")
        and target_to_bind is not None
        and (
            ctx.invoked_subcommand not in {"init", "reengineer"}
            or _is_initialized_project(target_to_bind)
        )
    ):
        bound = bind_from_args_or_env(bind_to, os.environ)
        # Init enables the journal after writing the scaffold. Resolving
        # the runtime core here would write before --dry-run is handled.
        if ctx.invoked_subcommand != "init":
            from src.tracing import resolve_native_core

            try:
                resolve_native_core(bound)
            except ValueError as exc:
                raise click.UsageError(str(exc)) from exc

    if quiet:
        return

    c = Console()
    if project:
        c.print(f"[dim]Project: {project}[/dim]")
    else:
        c.print("[dim]No project detected (cd to project dir or use -p)[/dim]")


# Import submodules to register all @cli.command() decorators
# (core commands only — a plugin's own commands register via
# SpecEditorPlugin.register_cli_commands below instead of here; see
# docs/PLUGINS.md).
from src.cli import (
    commands_agents,  # noqa: E402, F401
    commands_archive,  # noqa: E402, F401
    commands_build,  # noqa: E402, F401
    commands_core,  # noqa: E402, F401
    commands_diff,  # noqa: E402, F401
    commands_dispatcher,  # noqa: E402, F401
    commands_edit,  # noqa: E402, F401
    commands_export,  # noqa: E402, F401
    commands_export_helpers,  # noqa: E402, F401
    commands_fix,  # noqa: E402, F401
    commands_gate,  # noqa: E402, F401
    commands_impact,  # noqa: E402, F401
    commands_ingest,  # noqa: E402, F401
    commands_init,  # noqa: E402, F401
    commands_license,  # noqa: E402, F401
    commands_methodology,  # noqa: E402, F401
    commands_migrate,  # noqa: E402, F401
    commands_profile,  # noqa: E402, F401
    commands_publish,  # noqa: E402, F401
    commands_ui,  # noqa: E402, F401
    commands_update,  # noqa: E402, F401
    commands_view,  # noqa: E402, F401
)

# Register the license command group
from src.cli.commands_license import license_group

cli.add_command(license_group)

from src.cli.commands_vscode import vscode_group  # noqa: E402

cli.add_command(vscode_group)

# Project settings menu with the Hosts section (REQ-123)
from src.cli.commands_config import config_group  # noqa: E402

cli.add_command(config_group)

# The owner's write_approval queue for role MEMORY entries (COM-053)
from src.cli.commands_memory import memory_group  # noqa: E402

cli.add_command(memory_group)

from src.cli.commands_stats import stats_group  # noqa: E402

cli.add_command(stats_group)

# The owner's trace-level command (COM-857)
from src.cli.commands_trace import log_cmd, trace_group  # noqa: E402

cli.add_command(trace_group)


cli.add_command(log_cmd)

# Audit trail for a role's adaptive SOUL/skill changes (COM-104, COM-106)
from src.cli.commands_adaptation import adaptation_group  # noqa: E402

cli.add_command(adaptation_group)

# Plugin inventory and alternative-implementation choice (COM-1022, COM-1023)
from src.cli.commands_plugins import plugins_group  # noqa: E402

cli.add_command(plugins_group)

from src.cli.commands_chatgpt import account_group  # noqa: E402

cli.add_command(account_group)

from src.cli.commands_profile import profile_group  # noqa: E402

cli.add_command(profile_group)

from src.cli.commands_pack import pack_group  # noqa: E402

cli.add_command(pack_group)

from src.cli.commands_contribution import configure_contribution_cli  # noqa: E402

configure_contribution_cli(cli)

from src.cli.commands_bonus import configure_bonus_cli  # noqa: E402

configure_bonus_cli(cli)

from src.cli.commands_ops import ops_group  # noqa: E402

cli.add_command(ops_group)
for _ops_name in (
    "adaptation",
    "context",
    "element",
    "gate",
    "log",
    "memory",
    "profile",
    "stats",
    "trace",
):
    if _ops_name in cli.commands:
        ops_group.add_command(cli.commands[_ops_name], name=_ops_name)
