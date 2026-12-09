"""Representative live-project timing of the explicit dashboard validation.

Copies the live model (aspects/, project.yaml, methodology.yaml) to a temp
directory, so validate(fix=True) never writes the live project, and replays
what the dashboard does: run_validate with one request_id, each attempt
bounded by the interactive wait, retried with the same id until the report
arrives. The frontend wait (per attempt) is reported apart from the backend
cost (queue lookup / validation / refine phases of one execution). The
analysis-queue lookup reads the live queue; acceptance refines are counted,
not enqueued, to prove they are applied exactly once across retries.

While validation runs, ``--health-url`` is polled to show a slow validation
is not an unavailable server.

    env -u SPEC_EDITOR_PLUGINS_PATH .venv/bin/python scripts/measure_validation_timing.py \
        --project . --health-url http://127.0.0.1:8089/capabilities \
        --output .spec-editor/bug547-verification/live-timing-20261017.json

The server's structured log also writes to stdout, so ``--output`` is the
place to read the report from; stdout gets it only when no file is named.

@implements SRC-BUG-547
@implements WID-058 — one execution and one refine application per request id.
@implements CON-020 — frontend wait per attempt stays within the wait limit.
@implements REQ-048 — backend cost is reported and traced separately when
over the 200 ms MCP read budget.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BACKEND_BUDGET_MS = 200
FRONTEND_WAIT_LIMIT_MS = 10_000


def _copy_model(live: Path, target: Path) -> None:
    shutil.copytree(live / "aspects", target / "aspects")
    for name in ("project.yaml", "methodology.yaml"):
        if (live / name).exists():
            shutil.copy2(live / name, target / name)


async def _poll_health(url: str, samples: list[dict], stop: asyncio.Event) -> None:
    def probe() -> dict:
        started = time.monotonic()
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                status = response.status
        except Exception as exc:  # recorded, never raised: this is evidence
            status = repr(exc)
        return {"status": status, "ms": round((time.monotonic() - started) * 1000, 1)}

    while not stop.is_set():
        samples.append(await asyncio.to_thread(probe))
        try:
            await asyncio.wait_for(stop.wait(), 2)
        except TimeoutError:
            pass


def _trace_backend(storage, methodology, top: int = 15) -> dict:
    """Profile one more validation pass on the copy, apart from the frontend wait.

    @implements REQ-048 — an over-budget backend cost is traced on its own:
    the hottest functions by cumulative time, so the cost can be attributed.
    """
    import cProfile
    import pstats

    from src.mcp.validator import validate

    profiler = cProfile.Profile()
    started = time.monotonic()
    profiler.runcall(validate, storage, methodology, fix=True)
    ms = round((time.monotonic() - started) * 1000, 1)
    stats = pstats.Stats(profiler)
    rows = sorted(stats.stats.items(), key=lambda item: item[1][3], reverse=True)
    return {
        "validation_ms": ms,
        "hot_spots": [
            {
                "function": f"{Path(file).name}:{line}:{name}",
                "calls": calls,
                "cumulative_ms": round(cumulative * 1000, 1),
            }
            for (file, line, name), (_, calls, _, cumulative, _) in rows[:top]
        ],
    }


async def measure(live: Path, health_url: str | None) -> dict:
    import src.config as config
    from src.agents import tools
    from src.config.methodology import load_methodology
    from src.extensions.registry import get_extension
    from src.storage.filesystem import FilesystemStorage
    from src.tracing import bind_from_args_or_env

    backend: list[dict] = []

    class _Capture:
        def _record(self, event: str, **fields) -> None:
            if event == "validation_backend_timing":
                backend.append(fields)

        info = warning = _record

    real_logger = config.get_logger
    config.get_logger = lambda name=None: (
        _Capture() if name == tools.__name__ else real_logger(name)
    )

    refines: list[int] = []
    delivery = get_extension("delivery")

    class _Delivery:
        def analysis_queued_sources(self, path):
            return delivery.analysis_queued_sources(live)

        def queue_acceptance_refines(self, report, storage, path):
            refines.append(len(report.errors) + len(report.warnings))

    real_get_extension = tools.get_extension
    tools.get_extension = lambda name: (
        _Delivery() if name == "delivery" else real_get_extension(name)
    )

    with tempfile.TemporaryDirectory(prefix="validation-timing-") as tmp:
        copy = Path(tmp)
        _copy_model(live, copy)
        bind_from_args_or_env(copy)  # as the server does at start (MOD-004)
        storage = FilesystemStorage(copy)
        methodology = load_methodology(copy / "methodology.yaml")
        elements = len(storage.list_all())
        health: list[dict] = []
        stop = asyncio.Event()
        poller = (
            asyncio.create_task(_poll_health(health_url, health, stop))
            if health_url
            else None
        )
        attempts: list[dict] = []
        started = time.monotonic()
        try:
            while True:
                attempt_started = time.monotonic()
                try:
                    report = await tools.run_validate_tool(
                        storage, methodology, request_id="timing-check"
                    )
                    attempts.append(
                        {
                            "ms": round((time.monotonic() - attempt_started) * 1000, 1),
                            "outcome": "report",
                        }
                    )
                    break
                except TimeoutError:
                    attempts.append(
                        {
                            "ms": round((time.monotonic() - attempt_started) * 1000, 1),
                            "outcome": "still running",
                        }
                    )
            # One more retry with the same identity must replay, not execute.
            replay = await tools.run_validate_tool(
                storage, methodology, request_id="timing-check"
            )
        finally:
            stop.set()
            if poller:
                await poller
            config.get_logger = real_logger
            tools.get_extension = real_get_extension
        total_ms = round((time.monotonic() - started) * 1000, 1)
        phases = backend[0] if backend else {}
        over_budget = phases.get("total_ms", 0) > BACKEND_BUDGET_MS
        backend_trace = _trace_backend(storage, methodology) if over_budget else None

    return {
        "elements": elements,
        "frontend": {
            "attempts": attempts,
            "max_attempt_ms": max(a["ms"] for a in attempts),
            "wait_limit_ms": FRONTEND_WAIT_LIMIT_MS,
            "time_to_report_ms": total_ms,
        },
        "backend": {
            **{k: v for k, v in phases.items() if k.endswith("_ms")},
            "budget_ms": BACKEND_BUDGET_MS,
            "over_budget": over_budget,
            "trace": backend_trace,
        },
        "executions": len(backend),
        "refine_applications": len(refines),
        "replay_equal": replay == report,
        "health": health,
        "report": {
            "passed": report["passed"],
            "errors": len(report["errors"]),
            "warnings": len(report["warnings"]),
            "fixed": report.get("fixed"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--health-url")
    parser.add_argument("--output", type=Path, help="write the JSON report here")
    args = parser.parse_args()
    result = asyncio.run(measure(args.project.resolve(), args.health_url))
    report = json.dumps(result, indent=2, default=str)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n")
    else:
        print(report)
    healthy = all(s["status"] == 200 for s in result["health"])
    ok = (
        result["executions"] == 1
        and result["refine_applications"] == 1
        and result["replay_equal"]
        and result["frontend"]["max_attempt_ms"] <= FRONTEND_WAIT_LIMIT_MS
        and healthy
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
