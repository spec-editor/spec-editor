"""CLI: ``spec-editor adaptation`` — audit trail for a role's SOUL adaptation.

COM-104 requires every gate decision on a candidate learned rule to be
journaled with the evidence it was decided on — per-instance deltas, the
selection/holdout aggregates, which instances (if any) regressed, the
mini-batch's log ids, and the baseline/candidate SOUL versions — and to be
retrievable for audit afterwards::

    spec-editor adaptation log analyst
    spec-editor adaptation log analyst --json

:meth:`~skills_memory.api.SkillsMemoryService.replay_gate_history` holds
the read; this is the human/audit interface to it.

COM-105 also requires a manual way to resume a class's reflection cycle once
it has paused after too many consecutive rejected/rolled-back candidates::

    spec-editor adaptation resume "role=analyst|size=m|novelty=known|risk=low|domain=billing"

:meth:`~skills_memory.reflection_cycle.ReflectionCycleGate.resume_manual`
holds that write; this is the operator's interface to it.



"""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import dry_run_option, json_output_option
from src.extensions.symbols import plugin_symbol
from src.tracing import implements, implements_module

implements_module("COM-104", "COM-105")


console = Console()


@click.group(name="adaptation")
def adaptation_group() -> None:
    """Audit trail for a role's adaptive SOUL/skill changes (COM-104, COM-106)."""


@adaptation_group.command(name="log")
@click.argument("role")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
def gate_log(role: str, path: str, as_json: bool) -> None:
    """Show ``role``'s COM-104 replay-gate decisions, in chronological order."""
    SkillsMemoryService = plugin_symbol("skills_memory.api", "SkillsMemoryService")
    events = SkillsMemoryService(Path(path).resolve()).replay_gate_history(role)

    if as_json:
        click.echo(
            json.dumps(
                [event.model_dump(mode="json") for event in events],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not events:
        console.print(f"[dim]No replay-gate decisions recorded for {role!r}.[/dim]")
        return

    table = Table(title=f"{role} — replay-gate decisions (COM-104)")
    table.add_column("Timestamp")
    table.add_column("Verdict")
    table.add_column("Baseline → Candidate SOUL")
    table.add_column("Selection base→cand")
    table.add_column("Holdout base→cand")
    table.add_column("Degraded logs")
    table.add_column("Reason")
    for event in events:
        payload = event.payload
        selection = payload.get("selection_aggregate") or {}
        holdout = payload.get("holdout_aggregate") or {}
        degraded = payload.get("degraded_log_ids") or []
        table.add_row(
            event.timestamp.isoformat(),
            str(payload.get("verdict", "")),
            f"{payload.get('baseline_soul_version', '-')} -> "
            f"{payload.get('candidate_soul_version', '-')}",
            f"{selection.get('base', 0):.2f} -> {selection.get('candidate', 0):.2f}"
            if selection
            else "-",
            f"{holdout.get('base', 0):.2f} -> {holdout.get('candidate', 0):.2f}"
            if holdout
            else "-",
            ", ".join(degraded) if degraded else "-",
            str(payload.get("reason", "")) or "-",
        )
    console.print(table)


@adaptation_group.command(name="resume")
@click.argument("class_key")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@dry_run_option
@json_output_option
@implements("COM-105")
def resume(class_key: str, path: str, dry_run: bool = False) -> None:
    """Manually resume ``class_key``'s paused reflection cycle (COM-105)."""
    ReflectionCycleGate = plugin_symbol(
        "skills_memory.reflection_cycle", "ReflectionCycleGate"
    )
    gate = ReflectionCycleGate(Path(path).resolve())
    was_paused = gate.is_paused(class_key)
    if dry_run:
        console.print(
            f"[dim]Dry run — would resume class {class_key!r} (paused: {was_paused}).[/dim]"
        )
        return
    gate.resume_manual(class_key)
    if was_paused:
        console.print(f"[green]Resumed[/green] reflection for class {class_key!r}.")
    else:
        console.print(
            f"Class {class_key!r} was not paused; its failure count is reset."
        )
