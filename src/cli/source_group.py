"""The ``source`` click group, kept apart so no CLI module imports another to reach it."""

import click

from src.tracing import implements, implements_module

implements_module("REQ-464")


@click.group(name="source")
@implements("COM-596", "COM-598")
def source_group() -> None:
    """Requirement sources: add, import, sync, listen, list."""
