"""Operator, inspection, and debugging command group (``spec-editor ops``)."""

import click


@click.group(name="ops")
def ops_group() -> None:
    """Operator, inspection, and debugging commands."""
