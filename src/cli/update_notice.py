"""The one-line notice of a newer release after a CLI command on a terminal."""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from src.services.release_check import read_release_status
from src.tracing import implements, implements_module

implements_module("COM-2852")

QUIET_FLAGS = ("--json", "--quiet", "-q")
M_NOTICE = (
    "Update available: spec-editor {installed} -> {newer}. Run: spec-editor update"
)


@implements("COM-2852.print_update_notice", read_only=True)
def print_update_notice(
    args: Sequence[str], project_path: str | Path | None = None
) -> None:
    """One stderr line naming both versions, when a newer one is known.

    Silent for piped output, --json, a quiet flag and CI; never raises, so the
    command keeps its output and exit code.
    """
    with contextlib.suppress(Exception):
        if (
            list(args[:1]) == ["update"]  # it reports the versions itself
            or any(arg in QUIET_FLAGS for arg in args)
            or os.environ.get("SPEC_EDITOR_QUIET") == "1"
            or os.environ.get("CI")
            or not (sys.stdout.isatty() and sys.stderr.isatty())
        ):
            return
        status = read_release_status(project_path)
        if status.newer:
            sys.stdout.flush()
            click.echo(
                M_NOTICE.format(installed=status.installed, newer=status.newer),
                err=True,
            )
