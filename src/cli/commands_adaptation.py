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


_BOOTSTRAP_NOISE_PREFIXES = ("superseded", "empty candidate set")


def _normalize_failure_sig(payload: dict[str, object]) -> str:
    """Extract a concise recurring failure signature from explicit or live payloads."""
    raw = str(
        payload.get("failure_signature")
        or payload.get("signature")
        or payload.get("reason")
        or ""
    ).strip()
    if not raw:
        err = str(payload.get("error") or "").strip()
        if err:
            raw = err.splitlines()[0][:80].strip()
    low = raw.lower()
    if not raw or any(low.startswith(p) for p in _BOOTSTRAP_NOISE_PREFIXES):
        return ""
    return raw


def collect_bootstrap_candidates(
    project_path: Path, *, since_days: float = 7.0
) -> list[dict[str, object]]:
    """Derive bounded learned-rule candidates from historical journal failures."""
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.journal.store import is_unified_store

    if not is_unified_store(project_path):
        return []

    cutoff_iso = (datetime.now(UTC) - timedelta(days=since_days)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    events = list(
        JournalReader(project_path).iter_events(
            kinds=["task/attributed", "task/failed", "task/verify", "run/end"],
            since_ts=cutoff_iso,
        )
    )

    sig_tasks: dict[tuple[str, str], set[str]] = {}
    attr_tasks: dict[tuple[str, str], set[str]] = {}
    for ev in events:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        role = str(payload.get("role") or ev.agent or "coding").strip() or "coding"
        task_id = str(payload.get("task_id") or ev.run_id or "").strip()
        if not task_id:
            continue
        if ev.kind == "task/attributed":
            cat = str(payload.get("category") or "").strip().lower()
            if cat in {"prompt_skill", "brief_spec"}:
                attr_tasks.setdefault((role, cat), set()).add(task_id)
        if ev.kind in {"task/failed", "task/verify", "run/end"}:
            if ev.kind == "task/verify" and str(payload.get("verdict") or "") != "fail":
                continue
            if ev.kind == "run/end" and str(payload.get("status") or "") not in {
                "failed",
                "escalated",
                "blocked",
                "partial",
            }:
                continue
            sig = _normalize_failure_sig(payload)
            if sig:
                sig_tasks.setdefault((role, sig), set()).add(task_id)

    distill_fn = None
    try:
        distill_fn = plugin_symbol("skills_memory.distiller", "distill_actionable_rule")
    except Exception:
        distill_fn = None

    candidates: list[dict[str, object]] = []
    for (role, sig), tasks in sig_tasks.items():
        if len(tasks) < 2:
            continue
        sorted_tasks = sorted(tasks)
        rule_text = (
            f"Guard against recurring failure signature '{sig}' "
            f"in {role} tasks (bootstrapped from {len(sorted_tasks)} historical failures)."
        )
        if distill_fn is not None:
            try:
                lesson = distill_fn(
                    project_path,
                    role=role,
                    failure_signature=sig,
                    task_id=sorted_tasks[-1],
                    reason="recurring_failure_signature",
                )
                if getattr(lesson, "rule_text", ""):
                    rule_text = str(lesson.rule_text)
            except Exception:
                pass
        candidates.append(
            {
                "role": role,
                "reason": "recurring_failure_signature",
                "failure_signature": sig,
                "task_count": len(sorted_tasks),
                "task_ids": sorted_tasks[:10],
                "rule_text": rule_text,
            }
        )
    for (role, cat), tasks in attr_tasks.items():
        if len(tasks) < 2:
            continue
        sorted_tasks = sorted(tasks)
        candidates.append(
            {
                "role": role,
                "reason": f"{cat}_attribution",
                "failure_signature": "",
                "task_count": len(sorted_tasks),
                "task_ids": sorted_tasks[:10],
                "rule_text": (
                    f"Check {cat} checklist before completing {role} tasks "
                    f"(bootstrapped from {len(sorted_tasks)} {cat} attributions)."
                ),
            }
        )
    candidates.sort(
        key=lambda c: (
            -(c["task_count"] if isinstance(c["task_count"], int) else 0),
            str(c["role"]),
            str(c["reason"]),
        )
    )
    return candidates[:10]


@adaptation_group.command(name="bootstrap")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option(
    "--since-days",
    default=7.0,
    type=float,
    help="Historical lookback window in days (default: 7)",
)
@dry_run_option
@json_output_option
@implements("COM-101", "COM-3165", "COM-3172")
def bootstrap(
    path: str, since_days: float = 7.0, dry_run: bool = False
) -> dict[str, object]:
    """Seed initial adaptive rule candidates from historical journal data."""
    project = Path(path).resolve()
    candidates = collect_bootstrap_candidates(project, since_days=since_days)
    applied: list[dict[str, object]] = []
    skipped_missing_soul: list[dict[str, object]] = []

    if not dry_run and candidates:
        try:
            SkillsMemoryService = plugin_symbol(
                "skills_memory.api", "SkillsMemoryService"
            )
            service = SkillsMemoryService(project)
        except Exception:
            service = None
        if service is not None:
            for cand in candidates:
                role = str(cand["role"])
                soul_text = service.read_soul(role)
                if soul_text is None and hasattr(service, "read_shipped_soul"):
                    soul_text = service.read_shipped_soul(role)
                if soul_text is None:
                    skipped_missing_soul.append(cand)
                    continue
                soul_version = service.read_soul_version(role)
                raw_task_ids = cand.get("task_ids")
                task_ids = (
                    tuple(str(t) for t in raw_task_ids)
                    if isinstance(raw_task_ids, (list, tuple))
                    else ()
                )
                sig_val = str(cand.get("failure_signature") or "").strip() or None
                try:
                    service.add_learned_rule(
                        role,
                        str(cand["rule_text"]),
                        task_ids=task_ids,
                        soul_version=str(soul_version),
                        failure_signature=sig_val,
                    )
                except TypeError:
                    service.add_learned_rule(
                        role,
                        str(cand["rule_text"]),
                        task_ids=task_ids,
                        soul_version=str(soul_version),
                    )
                applied.append(cand)
        else:
            skipped_missing_soul = list(candidates)

    summary: dict[str, object] = {
        "since_days": since_days,
        "dry_run": dry_run,
        "candidates": candidates,
        "applied_count": len(applied),
        "skipped_missing_soul_count": len(skipped_missing_soul),
    }
    if not dry_run:
        console.print(
            f"Bootstrapped {len(applied)} rule(s) from {len(candidates)} candidate(s) "
            f"(skipped missing SOUL.md: {len(skipped_missing_soul)})."
        )
    else:
        console.print(
            f"[dim]Dry run — found {len(candidates)} candidate rule(s) over the last {since_days:g}d.[/dim]"
        )
        for cand in candidates:
            console.print(
                f"  - [{cand['role']}] ({cand['reason']}, n={cand['task_count']}): {cand['rule_text']}"
            )
    return summary
