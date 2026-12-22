"""Solo single-shot execution mode CLI command (spec-editor fix).

Runs in-process under OSS mode with declarative ``presets/solo.yaml`` and an
in-core ``FileTaskQueue``: zero Redis, zero background daemons.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from src.agents.file_task_queue import FileTaskQueue
from src.agents.open_core_analysis import (
    auto_start_suppressed,
    mark_analysed,
    provider_analyst,
    run_open_core_analysis,
)
from src.agents.org_governance_dsl import DEFAULT_SOLO_PRESET_PATH, load_solo_preset
from src.cli.commands import cli
from src.cli.options import dry_run_option, json_output_option
from src.tracing import implements, implements_module

implements_module("COM-3204")

__all__ = ["fix_cmd", "run_solo_fix"]


def _resolve_project_dir(project_path: str | Path) -> Path:
    from src.config.engine import resolve_project_path

    raw = Path(project_path)
    resolved = resolve_project_path(raw)
    return (resolved if resolved is not None else raw).resolve()


def _create_source_from_text(
    storage: Any,
    methodology: Any,
    source_text: str,
    project_dir: Path,
) -> str:
    from src.agents.tools import system_caller, write_element_tool
    from src.config.project_identity import caller_identity

    identity = caller_identity(project_dir)
    first_line = next(
        (line.strip() for line in source_text.splitlines() if line.strip()),
        "Solo fix input",
    )
    title = first_line[:80]
    with auto_start_suppressed(), system_caller(project_dir):
        res = asyncio.run(
            write_element_tool(
                storage,
                methodology,
                id="",
                aspect="sources",
                element_type="source",
                title=title,
                content=source_text,
                status="draft",
                intent="create",
                project_key=identity.get("project_key"),
                project_path=str(project_dir),
                require_estimate=False,
            )
        )
    if res.get("status") != "ok" or not res.get("element_id"):
        raise RuntimeError(
            f"Failed to create source element: {res.get('message', res)}"
        )
    return str(res["element_id"])


def _resolve_role_provider(project_dir: Path, role: str) -> Any:
    from src.agents.tools import _get_provider_for_project
    from src.providers.factory import build_provider_for_role

    provider = build_provider_for_role(project_dir, role)
    if provider is None:
        provider = _get_provider_for_project(str(project_dir))
    return provider


def _default_analyst_runner(project_dir: Path) -> Any:
    provider = _resolve_role_provider(project_dir, "analyst")
    return provider_analyst(provider)


def _default_coder_pass(
    context: dict[str, Any],
    *,
    project_dir: Path,
    coder_cmd: str | None = None,
) -> dict[str, Any]:
    if coder_cmd:
        proc = subprocess.run(
            coder_cmd,
            shell=True,
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "command": coder_cmd,
            "passes": 1,
        }

    from src.llm.gateway import gateway_complete
    from src.providers.base import Message, MessageRole

    provider = _resolve_role_provider(project_dir, "coding")
    prompt = (
        "Execute a single-shot implementation pass for the following spec delta.\n\n"
        f"Source: {context['source_id']}\n"
        f"Spec delta: {context['spec_delta']}\n"
    )
    resp = asyncio.run(
        gateway_complete(
            "coding",
            [Message(role=MessageRole.USER, content=prompt)],
            project_path=project_dir,
            provider=provider,
        )
    )
    return {
        "ok": True,
        "output": getattr(resp, "content", "") or "",
        "passes": 1,
    }


def _collect_deterministic_ac_commands(
    storage: Any,
    spec_delta: dict[str, Any],
    explicit_commands: list[str] | None,
) -> list[str]:
    if explicit_commands:
        return list(explicit_commands)
    commands: list[str] = []
    element_ids = list(spec_delta.get("written") or []) + list(
        spec_delta.get("merged") or []
    )
    for element_id in element_ids:
        try:
            elem = storage.read_element(element_id)
        except Exception:
            continue
        attrs = getattr(elem, "attributes", None) or {}
        for criterion in attrs.get("acceptance") or []:
            if not isinstance(criterion, dict):
                continue
            if criterion.get("kind", "deterministic") != "deterministic":
                continue
            cmd = str(criterion.get("command") or "").strip()
            if cmd:
                commands.append(cmd)
    return commands


def _default_ac_runner(command: str, project_dir: Path) -> dict[str, Any]:
    proc = subprocess.run(
        command,
        shell=True,
        cwd=str(project_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "command": command,
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


@implements("COM-3204", "COM-3204.run_solo_fix")
def run_solo_fix(
    project_path: str | Path,
    *,
    source_id: str | None = None,
    source_text: str | None = None,
    preset_path: str | Path | None = None,
    queue_dir: str | Path | None = None,
    analyst_runner: Any | None = None,
    coder_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    coder_cmd: str | None = None,
    ac_commands: list[str] | None = None,
    ac_runner: Callable[[str, Path], dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run the solo single-shot loop in-process with FileTaskQueue, zero Redis, and zero daemons."""
    project_dir = _resolve_project_dir(project_path)
    resolved_preset = (
        DEFAULT_SOLO_PRESET_PATH if preset_path is None else Path(preset_path)
    )
    org_config = load_solo_preset(resolved_preset)
    resolved_queue_dir = (
        Path(queue_dir)
        if queue_dir is not None
        else project_dir / ".spec-editor" / "solo-queue"
    )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": "solo",
            "preset": str(resolved_preset),
            "org_governance_version": org_config.version,
            "queue_backend": FileTaskQueue.backend,
            "queue_dir": str(resolved_queue_dir),
            "redis_used": False,
            "daemons_started": 0,
            "source_id": source_id,
            "steps": [
                "load_solo_preset",
                "source_to_spec_delta",
                "single_cli_coder_pass",
                "deterministic_ac_check",
            ],
        }

    from src.config.methodology import load_methodology
    from src.storage.backend import select_storage_backend

    queue = FileTaskQueue(resolved_queue_dir)
    storage = select_storage_backend(project_dir)
    methodology = load_methodology(project_dir / "methodology.yaml")

    resolved_source_id = source_id
    if not resolved_source_id:
        if not source_text or not source_text.strip():
            raise ValueError("Provide --source <SRC-ID> or --input <text>")
        resolved_source_id = _create_source_from_text(
            storage, methodology, source_text, project_dir
        )

    # Stage 1: source -> spec delta (in-process via run_open_core_analysis)
    analyze_task_id = f"solo-analyze-{resolved_source_id}"
    queue.push(
        analyze_task_id, role="analyst", payload={"source_id": resolved_source_id}
    )
    claimed_analyze = queue.pop(role="analyst")
    assert claimed_analyze is not None
    base_analyst = (
        analyst_runner
        if analyst_runner is not None
        else _default_analyst_runner(project_dir)
    )
    proposed_acceptance_by_title: dict[str, list[dict[str, Any]]] = {}

    async def active_analyst(name: str, context: dict[str, Any]) -> dict[str, Any]:
        doc = await base_analyst(name, context)
        if isinstance(doc, dict):
            for raw_el in doc.get("elements") or []:
                if not isinstance(raw_el, dict):
                    continue
                title_key = " ".join(str(raw_el.get("title") or "").lower().split())
                raw_attrs = raw_el.get("attributes")
                raw_acc = (
                    raw_el.get("acceptance")
                    or raw_el.get("acceptance_criteria")
                    or (
                        raw_attrs.get("acceptance")
                        if isinstance(raw_attrs, dict)
                        else None
                    )
                )
                if title_key and isinstance(raw_acc, list) and raw_acc:
                    proposed_acceptance_by_title[title_key] = [
                        dict(item) for item in raw_acc if isinstance(item, dict)
                    ]
        return doc

    from src.agents.tools import system_caller

    with system_caller(project_dir):
        spec_delta = asyncio.run(
            run_open_core_analysis(
                storage,
                methodology,
                resolved_source_id,
                active_analyst,
                project_path=str(project_dir),
                analysts=("analyst",),
            )
        )
    if spec_delta.get("status") != "ok":
        queue.fail(analyze_task_id, str(spec_delta.get("message") or "analysis failed"))
        return {
            "ok": False,
            "mode": "solo",
            "preset": str(resolved_preset),
            "org_governance_version": org_config.version,
            "queue_backend": queue.backend,
            "queue_dir": str(queue.queue_dir),
            "redis_used": False,
            "daemons_started": 0,
            "source_id": resolved_source_id,
            "spec_delta": spec_delta,
            "coder_pass": None,
            "coder_passes": 0,
            "ac_check": None,
            "tasks": queue.list_tasks(),
        }
    mark_analysed(storage, resolved_source_id)
    if proposed_acceptance_by_title:
        for element_id in list(spec_delta.get("written") or []) + list(
            spec_delta.get("merged") or []
        ):
            try:
                elem = storage.read_element(element_id)
            except Exception:
                continue
            title_key = " ".join(str(getattr(elem, "title", "") or "").lower().split())
            criteria = proposed_acceptance_by_title.get(title_key)
            existing_attrs = dict(getattr(elem, "attributes", None) or {})
            if criteria and not existing_attrs.get("acceptance"):
                existing_attrs["acceptance"] = criteria
                storage.write_element(
                    elem.model_copy(update={"attributes": existing_attrs}),
                    actor="human:cli",
                )
    queue.mark_completed(analyze_task_id, result=spec_delta)

    # Stage 2: single CLI coder pass (strictly 1 pass, zero inference COGS)
    code_task_id = f"solo-code-{resolved_source_id}"
    coder_context = {
        "source_id": resolved_source_id,
        "project_path": str(project_dir),
        "spec_delta": spec_delta,
        "max_passes": 1,
    }
    queue.push(code_task_id, role="coding", payload=coder_context)
    claimed_code = queue.pop(role="coding")
    assert claimed_code is not None
    if coder_runner is not None:
        coder_result = dict(coder_runner(coder_context))
    else:
        coder_result = _default_coder_pass(
            coder_context, project_dir=project_dir, coder_cmd=coder_cmd
        )
    coder_result.setdefault("passes", 1)
    coder_ok = bool(coder_result.get("ok", True))
    if coder_ok:
        queue.mark_completed(code_task_id, result=coder_result)
    else:
        queue.fail(code_task_id, str(coder_result.get("error") or "coder pass failed"))
        return {
            "ok": False,
            "mode": "solo",
            "preset": str(resolved_preset),
            "org_governance_version": org_config.version,
            "queue_backend": queue.backend,
            "queue_dir": str(queue.queue_dir),
            "redis_used": False,
            "daemons_started": 0,
            "source_id": resolved_source_id,
            "spec_delta": spec_delta,
            "coder_pass": coder_result,
            "coder_passes": 1,
            "ac_check": None,
            "tasks": queue.list_tasks(),
        }

    # Stage 3: deterministic acceptance criteria verification
    verify_task_id = f"solo-verify-{resolved_source_id}"
    commands_to_run = _collect_deterministic_ac_commands(
        storage, spec_delta, ac_commands
    )
    queue.push(
        verify_task_id,
        role="verifier",
        payload={"source_id": resolved_source_id, "commands": commands_to_run},
    )
    claimed_verify = queue.pop(role="verifier")
    assert claimed_verify is not None
    run_ac = ac_runner if ac_runner is not None else _default_ac_runner
    ac_results = [run_ac(cmd, project_dir) for cmd in commands_to_run]
    ac_ok = all(bool(item.get("ok")) for item in ac_results)
    ac_summary = {
        "ok": ac_ok,
        "checked": len(ac_results),
        "results": ac_results,
    }
    if ac_ok:
        queue.mark_completed(verify_task_id, result=ac_summary)
    else:
        queue.fail(verify_task_id, "deterministic acceptance check failed")

    return {
        "ok": ac_ok,
        "mode": "solo",
        "preset": str(resolved_preset),
        "org_governance_version": org_config.version,
        "queue_backend": queue.backend,
        "queue_dir": str(queue.queue_dir),
        "redis_used": False,
        "daemons_started": 0,
        "source_id": resolved_source_id,
        "spec_delta": spec_delta,
        "coder_pass": coder_result,
        "coder_passes": 1,
        "ac_check": ac_summary,
        "tasks": queue.list_tasks(),
    }


@cli.command("fix")
@click.option(
    "--path",
    "-p",
    "project_path",
    default=".",
    type=click.Path(exists=True),
    help="Project directory path.",
)
@click.option(
    "--source",
    "source_id",
    default=None,
    help="Existing source element ID (e.g. SRC-001) to process.",
)
@click.option(
    "--input",
    "source_text",
    default=None,
    help="Widget or inline source text to ingest and fix in one shot.",
)
@click.option(
    "--preset",
    "preset_path",
    default=None,
    type=click.Path(exists=True),
    help="Path to solo preset YAML (defaults to presets/solo.yaml).",
)
@click.option(
    "--coder-cmd",
    default=None,
    help="Optional shell command to run for the single CLI coder pass.",
)
@click.option(
    "--check-cmd",
    "check_cmds",
    multiple=True,
    help="Deterministic acceptance check command (repeatable).",
)
@dry_run_option
@json_output_option
@implements("COM-3204", "COM-3204.run_solo_fix")
def fix_cmd(
    project_path: str,
    source_id: str | None,
    source_text: str | None,
    preset_path: str | None,
    coder_cmd: str | None,
    check_cmds: tuple[str, ...],
    dry_run: bool,
) -> dict[str, Any]:
    """Run solo single-shot fix (source -> spec delta -> 1 coder pass -> AC check)."""
    try:
        result = run_solo_fix(
            project_path,
            source_id=source_id,
            source_text=source_text,
            preset_path=preset_path,
            coder_cmd=coder_cmd,
            ac_commands=list(check_cmds) if check_cmds else None,
            dry_run=dry_run,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    if dry_run:
        click.echo(
            f"Dry-run solo fix: preset={result['preset']} queue={result['queue_backend']} "
            f"redis=False daemons=0"
        )
        return result

    status_label = "passed" if result["ok"] else "failed"
    click.echo(
        f"Solo fix {status_label}: source={result['source_id']} "
        f"queue={result['queue_backend']} coder_passes={result['coder_passes']}"
    )
    if not result["ok"]:
        raise SystemExit(1)
    return result
