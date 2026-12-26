"""Multi-repository cost measurement runner for reengineer and docs export."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import time
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from src.agents.open_core_analysis import (
    _scope_files,
    provider_analyst,
    run_incremental_reengineer,
    run_open_core_reengineer,
    select_reengineer_phase_provider,
)
from src.agents.tools import system_caller
from src.cli.commands_export_helpers import _export_html, _export_srs
from src.config.methodology import load_methodology
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module

implements_module("COM-3258")

_IGNORED_COPY_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".spec-editor",
        "aspects",
        "logs",
        "dist",
        "build",
        "target",
    }
)

_SLASH_COMMENT_SUFFIXES = frozenset(
    {
        ".c",
        ".cpp",
        ".cs",
        ".go",
        ".h",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".php",
        ".rs",
        ".swift",
        ".ts",
        ".tsx",
    }
)


def _ignore_copy_entries(_src: str, names: list[str]) -> set[str]:
    return {name for name in names if name in _IGNORED_COPY_DIRS}


def _size_bucket(file_count: int, total_lines: int) -> str:
    if file_count <= 5 and total_lines <= 200:
        return "small"
    if file_count <= 20 and total_lines <= 2000:
        return "medium"
    return "large"


def _measure_repo_size(code_dir: Path) -> tuple[dict[str, Any], dict[str, Path]]:
    scoped = _scope_files(code_dir)
    total_bytes = 0
    total_lines = 0
    for path in scoped.values():
        try:
            total_bytes += path.stat().st_size
            total_lines += len(
                path.read_text(encoding="utf-8", errors="replace").splitlines()
            )
        except OSError:
            continue
    return (
        {
            "file_count": len(scoped),
            "total_bytes": total_bytes,
            "total_lines": total_lines,
            "size_bucket": _size_bucket(len(scoped), total_lines),
        },
        scoped,
    )


def _read_llm_run_totals(logs_dir: Path) -> dict[str, Any]:
    """Aggregate model call counts, token usage, and USD cost from JSONL run logs."""
    model_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    cost_usd = 0.0
    if not logs_dir.is_dir():
        return {
            "model_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
        }
    for jsonl_path in sorted(logs_dir.rglob("*.jsonl")):
        try:
            lines = jsonl_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get("kind", "model") != "model":
                continue
            model_calls += 1
            usage = record.get("usage")
            if isinstance(usage, dict):
                prompt_tokens += int(
                    usage.get("prompt_tokens") or usage.get("input_tokens") or 0
                )
                completion_tokens += int(
                    usage.get("completion_tokens") or usage.get("output_tokens") or 0
                )
            cost = record.get("cost")
            if isinstance(cost, (int, float)):
                cost_usd += float(cost)
    return {
        "model_calls": model_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost_usd": round(cost_usd, 6),
    }


def _delta_totals(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    prompt_tokens = max(0, int(after["prompt_tokens"]) - int(before["prompt_tokens"]))
    completion_tokens = max(
        0, int(after["completion_tokens"]) - int(before["completion_tokens"])
    )
    return {
        "model_calls": max(0, int(after["model_calls"]) - int(before["model_calls"])),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost_usd": round(
            max(0.0, float(after["cost_usd"]) - float(before["cost_usd"])), 6
        ),
    }


def _apply_incremental_change(code_dir: Path, scoped: dict[str, Path]) -> list[str]:
    """Apply a deterministic single-file edit in the isolated ``code_dir``."""
    if not scoped:
        return []
    target_rel = sorted(scoped.keys())[0]
    target_path = scoped[target_rel]
    suffix = target_path.suffix.lower()
    if suffix == ".py":
        addition = "\n\ndef _reengineer_incremental_probe() -> int:\n    return 1\n"
    elif suffix in _SLASH_COMMENT_SUFFIXES:
        addition = "\n// reengineer incremental measurement probe\n"
    else:
        addition = "\n# reengineer incremental measurement probe\n"
    existing = target_path.read_text(encoding="utf-8", errors="replace")
    target_path.write_text(existing + addition, encoding="utf-8")
    return [target_rel]


def _prepare_project_dir(repo_path: Path, project_dir: Path) -> None:
    project_dir.mkdir(parents=True, exist_ok=True)
    repo_methodology = repo_path / "methodology.yaml"
    if repo_methodology.is_file():
        shutil.copy2(repo_methodology, project_dir / "methodology.yaml")
    else:
        default_methodology = (
            resources.files("data") / "methodologies" / "software.yaml"
        )
        (project_dir / "methodology.yaml").write_text(
            default_methodology.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    repo_local = repo_path / "local.yaml"
    if repo_local.is_file():
        shutil.copy2(repo_local, project_dir / "local.yaml")


@implements("COM-3258")
def measure_reengineer_and_docs_cost(
    repos: Sequence[Path], output_path: Path | None = None
) -> dict[str, Any]:
    """Run first-pass reengineer, SRS/HTML docs export, and incremental update
    across ``repos`` and record a structured cost and documentation report.
    """
    repo_paths = [Path(repo).resolve() for repo in repos]
    if not repo_paths:
        raise ValueError("At least one repository path is required.")
    for repo_path in repo_paths:
        if not repo_path.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_path}")

    out_file = Path(output_path).resolve() if output_path is not None else None
    if out_file is not None:
        artifacts_root = out_file.parent / f"{out_file.stem}_artifacts"
    else:
        artifacts_root = Path(tempfile.mkdtemp(prefix="spec-editor-reengineer-cost-"))
    artifacts_root.mkdir(parents=True, exist_ok=True)

    repo_reports: list[dict[str, Any]] = []
    for idx, repo_path in enumerate(repo_paths, start=1):
        repo_work = artifacts_root / f"{idx}_{repo_path.name}"
        if repo_work.exists():
            shutil.rmtree(repo_work)
        code_dir = repo_work / "code"
        project_dir = repo_work / "project"
        docs_dir = repo_work / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)

        shutil.copytree(repo_path, code_dir, ignore=_ignore_copy_entries)
        _prepare_project_dir(repo_path, project_dir)

        size_metrics, scoped = _measure_repo_size(code_dir)
        storage = shared_storage(project_dir)
        methodology = load_methodology(project_dir / "methodology.yaml")
        logs_dir = project_dir / "logs" / "llm-runs"

        call_tracker = {"calls": 0, "source_chars": 0}

        async def analyst(name: str, context: dict[str, Any]) -> dict[str, Any]:
            call_tracker["calls"] += 1
            call_tracker["source_chars"] += len(str(context.get("source_text") or ""))
            provider = select_reengineer_phase_provider(
                str(project_dir), str(context.get("phase") or "")
            )
            return await provider_analyst(provider)(name, context)

        # 1. First-pass reengineer
        before_first = _read_llm_run_totals(logs_dir)
        calls_before_first = call_tracker["calls"]
        chars_before_first = call_tracker["source_chars"]
        t0 = time.monotonic()
        with system_caller(project_dir):
            first_result = asyncio.run(
                run_open_core_reengineer(
                    storage,
                    methodology,
                    code_dir,
                    analyst,
                    str(project_dir),
                    phases=("structure",),
                    max_passes=1,
                )
            )
        first_duration = round(time.monotonic() - t0, 4)
        after_first = _read_llm_run_totals(logs_dir)
        first_delta = _delta_totals(before_first, after_first)
        first_pass_metrics = {
            **first_delta,
            "model_calls": first_delta["model_calls"]
            or max(0, call_tracker["calls"] - calls_before_first),
            "source_chars_sent": max(
                0, call_tracker["source_chars"] - chars_before_first
            ),
            "duration_seconds": first_duration,
            "status": str(first_result.get("status") or ""),
            "passes": int(first_result.get("passes") or 0),
            "phases_completed": list(first_result.get("phases_completed") or []),
            "written_count": len(first_result.get("written") or []),
            "merged_count": len(first_result.get("merged") or []),
        }

        # 2. Documentation export (SRS Markdown + HTML)
        srs_md_path = docs_dir / "srs.md"
        srs_html_path = docs_dir / "srs.html"
        t_docs = time.monotonic()
        _export_srs(storage, project_dir, str(srs_md_path), None)
        _export_html(storage, project_dir, str(srs_html_path))
        docs_duration = round(time.monotonic() - t_docs, 4)
        documentation = {
            "srs_path": str(srs_md_path),
            "srs_bytes": srs_md_path.stat().st_size if srs_md_path.is_file() else 0,
            "html_path": str(srs_html_path),
            "html_bytes": srs_html_path.stat().st_size
            if srs_html_path.is_file()
            else 0,
            "duration_seconds": docs_duration,
        }

        # 3. Incremental update on a single changed file
        changed_files = _apply_incremental_change(code_dir, scoped)
        before_inc = _read_llm_run_totals(logs_dir)
        calls_before_inc = call_tracker["calls"]
        chars_before_inc = call_tracker["source_chars"]
        t_inc = time.monotonic()
        with system_caller(project_dir):
            inc_result = asyncio.run(
                run_incremental_reengineer(
                    storage,
                    methodology,
                    code_dir,
                    analyst,
                    str(project_dir),
                    changed_files,
                    phases=("structure",),
                    max_passes=1,
                )
            )
        inc_duration = round(time.monotonic() - t_inc, 4)
        after_inc = _read_llm_run_totals(logs_dir)
        inc_delta = _delta_totals(before_inc, after_inc)
        incremental_metrics = {
            **inc_delta,
            "model_calls": inc_delta["model_calls"]
            or max(0, call_tracker["calls"] - calls_before_inc),
            "source_chars_sent": max(
                0, call_tracker["source_chars"] - chars_before_inc
            ),
            "duration_seconds": inc_duration,
            "status": str(inc_result.get("status") or ""),
            "passes": int(inc_result.get("passes") or 0),
            "phases_completed": list(inc_result.get("phases_completed") or []),
            "changed_files": list(inc_result.get("changed_files") or changed_files),
            "written_count": len(inc_result.get("written") or []),
            "merged_count": len(inc_result.get("merged") or []),
            "retired_count": len(inc_result.get("retired") or []),
        }

        first_cost = float(first_pass_metrics["cost_usd"])
        inc_cost = float(incremental_metrics["cost_usd"])
        cost_ratio = round(inc_cost / first_cost, 4) if first_cost > 0 else None

        repo_reports.append(
            {
                "repo": repo_path.name,
                "repo_path": str(repo_path),
                "size": size_metrics,
                "first_pass": first_pass_metrics,
                "incremental_update": incremental_metrics,
                "documentation": documentation,
                "cost_ratio": cost_ratio,
            }
        )

    report: dict[str, Any] = {
        "repo_count": len(repo_reports),
        "repositories": repo_reports,
        "totals": {
            "first_pass_cost_usd": round(
                sum(float(r["first_pass"]["cost_usd"]) for r in repo_reports), 6
            ),
            "incremental_update_cost_usd": round(
                sum(float(r["incremental_update"]["cost_usd"]) for r in repo_reports), 6
            ),
            "first_pass_tokens": sum(
                int(r["first_pass"]["total_tokens"]) for r in repo_reports
            ),
            "incremental_update_tokens": sum(
                int(r["incremental_update"]["total_tokens"]) for r in repo_reports
            ),
            "first_pass_model_calls": sum(
                int(r["first_pass"]["model_calls"]) for r in repo_reports
            ),
            "incremental_update_model_calls": sum(
                int(r["incremental_update"]["model_calls"]) for r in repo_reports
            ),
        },
        "output_path": str(out_file) if out_file is not None else None,
    }

    if out_file is not None:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return report
