"""Dual-backend TDD parity contract runner and phase cutover gate."""

from __future__ import annotations

import argparse
import math
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3070")

SUPPORTED_BACKENDS: tuple[str, ...] = ("python", "rust")
CONTRACT_CATEGORIES: tuple[str, ...] = (
    "http",
    "json_rpc",
    "storage",
    "journal",
    "traces",
    "queue",
    "slot",
    "done_gate",
)

SE_SERVER_CATEGORIES: tuple[str, ...] = (
    "http",
    "json_rpc",
    "storage",
    "journal",
    "traces",
)

SE_LOOP_CATEGORIES: tuple[str, ...] = (
    "queue",
    "slot",
    "done_gate",
)

PHASE_CONTRACT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "se-server": SE_SERVER_CATEGORIES,
    "phase1": SE_SERVER_CATEGORIES,
    "se-loop": SE_LOOP_CATEGORIES,
    "phase2": SE_LOOP_CATEGORIES,
}

DEFAULT_CONTRACT_SUITE: dict[str, tuple[str, ...]] = {
    "http": ("tests/test_mcp_server.py",),
    "json_rpc": ("tests/test_mcp_server.py",),
    "storage": ("tests/test_remote_storage.py",),
    "journal": ("tests/test_journal.py",),
    "traces": ("tests/test_trace_level.py",),
    "queue": ("tests/test_contribution_queue.py",),
    "slot": ("tests/test_worker_manager_after_restart.py",),
    "done_gate": ("tests/test_record_criterion_result.py",),
}

DEFAULT_CUTOVER_LIMITS: dict[str, float] = {
    "max_rss_mb": 300.0,
    "max_p90_ms": 100.0,
    "min_concurrency_cores": 24.0,
    "max_concurrency_cores": 32.0,
    "speed_tolerance": 0.05,
}

PHASE_CUTOVER_LIMITS: dict[str, dict[str, float]] = {
    "se-server": {
        "max_rss_mb": 300.0,
    },
    "phase1": {
        "max_rss_mb": 300.0,
    },
    "se-loop": {
        "max_rss_mb": 150.0,
        "max_cpu_pct": 5.0,
    },
    "phase2": {
        "max_rss_mb": 150.0,
        "max_cpu_pct": 5.0,
    },
}


def _normalize_backend(backend: str) -> str:
    if not isinstance(backend, str):
        raise ValueError(
            f"unsupported backend {backend!r}; expected one of: {', '.join(SUPPORTED_BACKENDS)}"
        )
    value = backend.strip()
    if value.startswith("--backend="):
        value = value[len("--backend=") :].strip()
    if value not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"unsupported backend {backend!r}; expected one of: {', '.join(SUPPORTED_BACKENDS)}"
        )
    return value


def resolve_contract_targets(
    contract_tests: Sequence[str] | Mapping[str, Sequence[str]] | None = None,
    *,
    categories: Sequence[str] | None = None,
    root: Path | None = None,
    require_existing: bool = False,
) -> list[str]:
    """Resolve and validate the ordered black-box contract test list."""
    if contract_tests is None:
        suite: Mapping[str, Sequence[str]] = DEFAULT_CONTRACT_SUITE
    elif isinstance(contract_tests, Mapping):
        suite = contract_tests
    else:
        targets = [str(item).strip() for item in contract_tests if str(item).strip()]
        if not targets:
            raise ValueError(
                "black-box contract suite must be non-empty before running parity"
            )
        return _dedupe_and_verify_paths(
            targets, root=root, require_existing=require_existing
        )

    required_categories = (
        tuple(categories) if categories is not None else CONTRACT_CATEGORIES
    )
    missing: list[str] = []
    ordered: list[str] = []
    for category in required_categories:
        entries = suite.get(category)
        cleaned = [str(item).strip() for item in (entries or ()) if str(item).strip()]
        if not cleaned:
            missing.append(category)
        else:
            ordered.extend(cleaned)

    if missing:
        raise ValueError(
            "missing required black-box contract tests for categories: "
            + ", ".join(missing)
        )

    return _dedupe_and_verify_paths(
        ordered, root=root, require_existing=require_existing
    )


def _dedupe_and_verify_paths(
    targets: Sequence[str],
    *,
    root: Path | None = None,
    require_existing: bool = False,
) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for target in targets:
        if target not in seen:
            seen.add(target)
            unique.append(target)

    if require_existing:
        base = root if root is not None else Path.cwd()
        missing_paths: list[str] = []
        for target in unique:
            file_part = target.split("::", 1)[0]
            candidate = Path(file_part)
            if not candidate.is_absolute():
                candidate = base / candidate
            if not candidate.exists():
                missing_paths.append(file_part)
        if missing_paths:
            raise FileNotFoundError(
                "black-box contract tests must exist before Rust implementation: "
                + ", ".join(missing_paths)
            )
    return unique


@implements("COM-3070", "COM-3070.run_dual_backend_parity")
def run_dual_backend_parity(
    backend: str,
    *,
    contract_tests: Sequence[str] | Mapping[str, Sequence[str]] | None = None,
    categories: Sequence[str] | None = None,
    runner: Callable[[list[str], dict[str, str]], int] | None = None,
    extra_args: Sequence[str] = (),
    root: Path | None = None,
    require_existing: bool = False,
) -> int:
    """Run the black-box contract suite against --backend=python or --backend=rust."""
    normalized = _normalize_backend(backend)
    targets = resolve_contract_targets(
        contract_tests,
        categories=categories,
        root=root,
        require_existing=require_existing,
    )
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        f"--backend={normalized}",
        *extra_args,
        *targets,
    ]
    env = {**os.environ, "SPEC_EDITOR_PARITY_BACKEND": normalized}
    if runner is not None:
        return int(runner(cmd, env))
    completed = subprocess.run(cmd, env=env, check=False)
    return int(completed.returncode)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        return None
    return numeric


@implements("COM-3070", "COM-3070.evaluate_phase_cutover")
def evaluate_phase_cutover(
    parity_passed: bool,
    benchmark_result: dict[str, Any],
    *,
    limits: Mapping[str, float] | None = None,
) -> bool:
    """Allow phase cutover only when 100% parity and RSS/p90/concurrency benchmarks pass."""
    if parity_passed is not True:
        return False
    if not isinstance(benchmark_result, Mapping) or not benchmark_result:
        return False

    effective_limits = dict(DEFAULT_CUTOVER_LIMITS)
    phase = str(benchmark_result.get("phase") or "").strip().lower()
    if phase in PHASE_CUTOVER_LIMITS:
        effective_limits.update(PHASE_CUTOVER_LIMITS[phase])
    if limits:
        effective_limits.update(limits)

    if phase in ("se-server", "phase1"):
        if benchmark_result.get("real_data") is not True:
            return False
    elif benchmark_result.get("real_data") is False:
        return False

    if benchmark_result.get("concurrency_passed") is False:
        return False

    failed_requests = benchmark_result.get("failed_requests", 0)
    failed_count = _finite_number(failed_requests)
    if failed_count is None or failed_count > 0:
        return False

    parity_pass_rate = benchmark_result.get("parity_pass_rate")
    if parity_pass_rate is not None:
        rate = _finite_number(parity_pass_rate)
        if rate is None or rate < 1.0:
            return False

    if phase in PHASE_CONTRACT_CATEGORIES and "parity_categories" in benchmark_result:
        raw_categories = benchmark_result.get("parity_categories")
        if isinstance(raw_categories, (str, bytes)) or not isinstance(
            raw_categories, (Sequence, set, frozenset)
        ):
            return False
        verified = {str(item).strip() for item in raw_categories}
        if not set(PHASE_CONTRACT_CATEGORIES[phase]).issubset(verified):
            return False

    rss_mb = _finite_number(benchmark_result.get("rss_mb"))
    if rss_mb is None or rss_mb <= 0.0 or rss_mb >= effective_limits["max_rss_mb"]:
        return False
    baseline_rss = benchmark_result.get("baseline_rss_mb")
    if baseline_rss is not None:
        base_rss_val = _finite_number(baseline_rss)
        if base_rss_val is None or rss_mb >= base_rss_val:
            return False

    p90_raw = benchmark_result.get("p90_latency_ms", benchmark_result.get("p90_ms"))
    p90_ms = _finite_number(p90_raw)
    if p90_ms is None or p90_ms < 0.0 or p90_ms > effective_limits["max_p90_ms"]:
        return False
    baseline_p90 = benchmark_result.get(
        "baseline_p90_latency_ms", benchmark_result.get("baseline_p90_ms")
    )
    if baseline_p90 is not None:
        base_p90_val = _finite_number(baseline_p90)
        tolerance = effective_limits["speed_tolerance"]
        if base_p90_val is None or p90_ms > base_p90_val * (1.0 + tolerance):
            return False

    cores_raw = benchmark_result.get(
        "concurrency_cores",
        benchmark_result.get("cores", benchmark_result.get("slots")),
    )
    cores = _finite_number(cores_raw)
    if (
        cores is None
        or cores < effective_limits["min_concurrency_cores"]
        or cores > effective_limits["max_concurrency_cores"]
    ):
        return False

    max_cpu_pct = effective_limits.get("max_cpu_pct")
    if max_cpu_pct is not None:
        cpu_pct = _finite_number(benchmark_result.get("cpu_pct"))
        if cpu_pct is None or cpu_pct < 0.0 or cpu_pct >= max_cpu_pct:
            return False

    return True


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for dual-backend parity contract execution."""
    parser = argparse.ArgumentParser(
        description="Run the dual-backend black-box parity contract suite."
    )
    parser.add_argument(
        "--backend",
        required=True,
        choices=SUPPORTED_BACKENDS,
        help="Backend under test (python or rust).",
    )
    args, extra = parser.parse_known_args(argv)
    return run_dual_backend_parity(args.backend, extra_args=extra)


if __name__ == "__main__":
    raise SystemExit(main())
