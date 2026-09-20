"""CLI commands for spec-editor."""

import shutil
from importlib import resources
from pathlib import Path

import click
import yaml
from rich.console import Console
from rich.table import Table

from src.config import get_logger
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.config.settings import (
    AgentConfig,
    AgentsConfig,
    create_provider,
)
from src.mcp.metrics import MetricsReport, compute_metrics
from src.mcp.validator import ValidationReport, validate
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements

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


def _quiet_logging() -> None:
    """Route structlog/logging output to stderr for machine-readable runs.

    Mirrors the configuration ``spec-editor run`` (``src/main.py``) and
    ``spec-editor mcp`` (``src/mcp/server.py``) already apply: without it,
    structlog has no explicit configuration on the plain CLI path and
    falls back to its default ``PrintLoggerFactory``, which writes every
    call (including ``logger.debug(...)``) straight to stdout — the same
    stream a ``--json`` command prints its payload to.
    """
    import logging

    import structlog

    for handler in logging.root.handlers[:]:
        logging.root.removeHandler(handler)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.dev.ConsoleRenderer(colors=False),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


@click.group()
@click.version_option(version=_get_version(), prog_name="spec-editor")
@click.pass_context
@implements("SRC-008")
@implements("MOD-005")
def cli(ctx):
    """Spec Editor — AI agents for requirements development.

    Prints a "Project: <path>" (or "No project detected") preamble line
    before every subcommand runs — suppressed when ``--json`` appears
    anywhere in the invoked command line (so ``--json`` output stays
    parseable without slicing) or when the ``SPEC_EDITOR_QUIET``
    environment variable is set to ``"1"``. In that same quiet mode, log
    output (structlog has no explicit configuration on this path, so it
    defaults to printing every call straight to stdout) is redirected to
    stderr instead, the same way ``spec-editor run``/``spec-editor mcp``
    already configure it — otherwise it would land in the same stream as
    the JSON payload and break `json.loads` on the caller's end.
    """
    import os
    import sys
    from pathlib import Path

    from rich.console import Console

    from src.config.engine import resolve_project_path

    cwd = Path.cwd()
    project = None
    # Auto-detect: check current dir, then parent, then grandparent
    # Also check spec-editor subfolder at each level
    for candidate in [cwd, cwd.parent, cwd.parent.parent]:
        resolved = resolve_project_path(candidate)
        if resolved is not None or (candidate / "local.yaml").exists():
            project = resolved if resolved is not None else candidate
            break

    ctx.ensure_object(dict)
    ctx.obj["project_path"] = str(project) if project else None

    quiet = "--json" in sys.argv or os.environ.get("SPEC_EDITOR_QUIET") == "1"
    if quiet:
        _quiet_logging()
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
    commands_core,  # noqa: E402, F401
    commands_diff,  # noqa: E402, F401
    commands_edit,  # noqa: E402, F401
    commands_export,  # noqa: E402, F401
    commands_export_helpers,  # noqa: E402, F401
    commands_ingest,  # noqa: E402, F401
    commands_init,  # noqa: E402, F401
    commands_license,  # noqa: E402, F401
    commands_methodology,  # noqa: E402, F401
    commands_migrate,  # noqa: E402, F401
    commands_shutdown,  # noqa: E402, F401
    commands_view,  # noqa: E402, F401
)

# Register the license command group
from src.cli.commands_license import license_group

cli.add_command(license_group)

# Plugin-owned CLI commands — discovered via hooks; see docs/PLUGINS.md.
try:
    from src.hooks import get_plugins

    for _plugin in get_plugins():
        try:
            _plugin.register_cli_commands(cli)
        except Exception:
            pass
except ImportError:
    pass
