"""Shared CLI options: every command takes ``--json``; see COM-600."""

import contextlib
import functools
import io
import json

import click

from src.tracing import implements, implements_module

implements_module("COM-600")


@implements(
    "COM-598", "COM-2875", note="json gives valid JSON. Whatever way the command"
)
def json_output_option(func):
    """Add ``--json``: run the command with stdout captured and print
    ``{"ok": bool, "output": str}`` instead. The wrapped function does not
    receive the flag.

    ends -- exit, click error, abort or any other exception -- the JSON line
    is printed, the error text goes into ``output`` and ``ok`` is false."""

    @click.option("--json", "json_output", is_flag=True, help="Output as JSON")
    @functools.wraps(func)
    def wrapper(*args, json_output: bool = False, **kwargs):
        if not json_output:
            return func(*args, **kwargs)
        import traceback

        from src.cli.commands import suppress_cli_debug_logs

        suppress_cli_debug_logs()
        buf = io.StringIO()
        code = 0
        extra: dict = {}
        with contextlib.redirect_stdout(buf):
            try:
                returned = func(*args, **kwargs)
                if isinstance(returned, dict):
                    extra = returned
            except SystemExit as exc:
                code = (
                    exc.code if isinstance(exc.code, int) else int(exc.code is not None)
                )
            except click.exceptions.Exit as exc:
                code = exc.exit_code
            except click.ClickException as exc:
                buf.write(f"Error: {exc.format_message()}\n")
                code = exc.exit_code
            except click.Abort:
                buf.write("Aborted!\n")
                code = 1
            except Exception as exc:
                from src.cli.commands import cli, format_provider_unavailable

                message = format_provider_unavailable(exc)
                if message is not None:
                    cli._ran_in = ()
                    buf.write(f"Error: {message}\n")
                else:
                    buf.write(traceback.format_exc())
                code = 1
        click.echo(
            json.dumps(
                {"ok": code == 0, "output": buf.getvalue(), **extra},
                ensure_ascii=False,
            )
        )
        raise SystemExit(code)

    return wrapper


def dry_run_option(func):
    """Add ``--dry-run`` (passed to the function as ``dry_run``)."""
    return click.option(
        "--dry-run", is_flag=True, help="Show what would change without changing it"
    )(func)


def yes_option(func):
    """Add ``--yes`` (passed to the function as ``yes``)."""
    return click.option(
        "--yes", "-y", is_flag=True, help="Do not ask for confirmation"
    )(func)


def installation_path_option(func):
    """-p/--path for commands whose data belongs to the installation (accounts),
    so the project does not change the result and is not passed on."""
    return click.option(
        "--path",
        "-p",
        default=".",
        type=click.Path(exists=True),
        expose_value=False,
        help="Project path",
    )(func)
