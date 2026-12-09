"""Controlled native-core off/on benchmark on an isolated copy of the model.

Copies the model (aspects/, project.yaml, methodology.yaml) to a temp directory
and runs two fresh processes on it: ``native_core`` empty (off) and
``native_core: [model]`` (on). Each process measures cold load (storage
construction plus the first listing), reading all elements and its resident
memory. The numbers are journalled to the project as ``native-core/benchmark``
with the release (VERSION). With the core on, memory must be lower than with it
off, cold load and read-all must be at least as fast; exit 1 otherwise.

    env -u SPEC_EDITOR_PLUGINS_PATH .venv/bin/python scripts/benchmark_core.py --project .

@implements COM-2000
@implements COM-2000.run_core_benchmark
@implements COM-1999 -- the memory comparison proves the Rust index is the only store.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: Timing noise allowance for "at least as fast" (a fraction of the off time).
SPEED_TOLERANCE = 0.05


def _copy_model(live: Path, target: Path) -> None:
    shutil.copytree(live / "aspects", target / "aspects")
    for name in ("project.yaml", "methodology.yaml"):
        if (live / name).exists():
            shutil.copy2(live / name, target / name)


def _rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux kilobytes.
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def _measure(project: Path, mode: str) -> dict:
    """Child process: one mode, fresh interpreter."""
    from src.tracing import bind_process_project, resolve_native_core

    bind_process_project(project)
    replaced: list[str] = []
    if mode == "on":
        replaced = sorted(resolve_native_core(project, control=True))
        if not replaced:
            raise SystemExit("native core did not install; see the native-core journal")
    started = time.perf_counter()
    from src.storage.filesystem import FilesystemStorage
    from src.storage.queries import load_all_elements

    storage = FilesystemStorage(project)
    summaries = storage.list_all()
    cold_load_s = time.perf_counter() - started
    started = time.perf_counter()
    elements = load_all_elements(storage)
    read_all_s = time.perf_counter() - started
    return {
        "mode": mode,
        "components": replaced,
        "summaries": len(summaries),
        "elements": len(elements),
        "cold_load_s": round(cold_load_s, 4),
        "read_all_s": round(read_all_s, 4),
        "rss_mb": round(_rss_mb(), 1),
    }


def _run_child(project: Path, mode: str) -> dict:
    out = subprocess.run(
        [
            sys.executable,
            "-I",
            str(Path(__file__).resolve()),
            "--child",
            mode,
            "--project",
            str(project),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT)},
    )
    if out.returncode != 0:
        raise RuntimeError(
            f"{mode} run failed: {out.stderr.strip() or out.stdout.strip()}"
        )
    return json.loads(out.stdout.strip().splitlines()[-1])


def judge(off: dict, on: dict) -> list[str]:
    """The COM-2000 acceptance: memory lower, load and read-all not slower."""
    failures = []
    if on["rss_mb"] >= off["rss_mb"]:
        failures.append(
            f"memory not lower: on {on['rss_mb']} MB >= off {off['rss_mb']} MB"
        )
    for key in ("cold_load_s", "read_all_s"):
        if on[key] > off[key] * (1 + SPEED_TOLERANCE):
            failures.append(f"{key} slower: on {on[key]} s > off {off[key]} s")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--child", choices=("off", "on"))
    parser.add_argument("--no-journal", action="store_true")
    args = parser.parse_args()
    project = Path(args.project).resolve()
    if args.child:
        print(json.dumps(_measure(project, args.child)))
        return 0

    with tempfile.TemporaryDirectory(prefix="core-bench-") as tmp:
        copy = Path(tmp) / "model"
        copy.mkdir()
        _copy_model(project, copy)
        (copy / "local.yaml").write_text("native_core: []\n", encoding="utf-8")
        off = _run_child(copy, "off")
        (copy / "local.yaml").write_text("native_core: [model]\n", encoding="utf-8")
        on = _run_child(copy, "on")

    failures = judge(off, on)
    release = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    report = {
        "release": release,
        "off": off,
        "on": on,
        "passed": not failures,
        "failures": failures,
    }
    if not args.no_journal:
        from src.journal.writer import JournalWriter

        JournalWriter(project).append("native-core/benchmark", report)
    print(json.dumps(report, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
