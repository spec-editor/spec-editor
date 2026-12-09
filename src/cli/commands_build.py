"""CLI: ``spec-editor build hotfix <patch>``.

Applies a patch to the pinned build and the tree under the owner policy, proves
it in a subprocess, rolls back on failure and journals the outcome; after a
green self-check it restarts only the live processes loading the changed modules.



"""

from __future__ import annotations

import json
from pathlib import Path

import click

from src.cli.commands import cli, console
from src.cli.options import dry_run_option, json_output_option
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-2541", "COM-2542", "COM-600", "COM-1250")


@cli.group(name="build")
def build_group() -> None:
    """Operate on the pinned build."""


@build_group.command(name="hotfix")
@click.argument("patch", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--role", required=True, help="Role of the caller (owner, devops, duty-coordinator)"
)
@click.option(
    "--policy",
    "policy_file",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help='JSON of the owner policy: {"roles": [...], "paths": [...]}',
)
@click.option(
    "--build",
    "build_root",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="Directory of the pinned build to patch",
)
@click.option(
    "--tree",
    "tree_root",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Directory of the source tree to patch",
)
@click.option(
    "--module", "modules", multiple=True, help="Module to import in the self-check"
)
@click.option(
    "--test", "tests", multiple=True, help="Test selection to run in the self-check"
)
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
def build_hotfix(
    patch, role, policy_file, build_root, tree_root, modules, tests, path, dry_run
) -> None:
    """Apply PATCH to the build and the tree; roll back if the self-check fails."""
    import os

    from src.build_hotfix import apply_build_hotfix
    from src.hotfix_restart import restart_changed_processes
    from src.tracing import bind_from_args_or_env

    project = Path(path).resolve()
    build = Path(build_root).resolve()
    if not dry_run:
        bind_from_args_or_env(project, os.environ)

    def emit(kind, payload):
        emit_op_event(
            kind,
            "info",
            kind,
            dict(payload),
            element_id="COM-2541",
            operation="build_hotfix",
            delivery=True,
            project_path=project,
        )

    @implements(
        "COM-2542", note="restart only the live processes loading the changed modules."
    )
    def restart(changed, ok):

        return restart_changed_processes(build, changed, ok, emit)

    result = apply_build_hotfix(
        Path(patch).read_text(encoding="utf-8"),
        role=role,
        policy=json.loads(Path(policy_file).read_text(encoding="utf-8")),
        build_root=build,
        tree_root=Path(tree_root).resolve(),
        modules=modules,
        tests=tests,
        emit=emit,
        restart=restart,
        dry_run=dry_run,
    )
    if result.status == "dry-run":
        console.print(f"would apply to: {', '.join(result.files)}")
        return
    if result.status != "applied":
        raise click.ClickException(f"hotfix {result.status}: {result.detail}")
    console.print(
        f"applied {len(result.files)} file(s); restarted: {', '.join(result.restarted) or 'none'}"
    )
