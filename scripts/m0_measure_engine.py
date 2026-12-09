#!/usr/bin/env python3
"""Phase M0 measurement of one engine process (memory RSS and start time).

@implements REQ-142

Runs ONLY on a copy of the installation with a separate state directory
(SPEC_EDITOR_LOOP_STATE_DIR), so the live ``control-loop.json`` and
``control-supervisor.json`` (one record per machine) are never touched.
Measures an empty project and this project with the journal hot window and
prints four figures plus date and conditions, ready to paste into the
consequences of the control-form decision record.

The copy takes the journal store ``runtime/events.db`` (a consistent sqlite
backup) without projection snapshots, so the start folds the hot window. Its
``local.yaml`` is repointed at the copy and loses the queue and the channels;
the sweep thread and the worker auto-start are off, so the copy dispatches
nothing and calls no LLM.

Usage: python scripts/m0_measure_engine.py [--timeout 120] [--state-dir DIR]
"""

from __future__ import annotations

import argparse
import datetime
import os
import platform
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Skipped at any depth, and skipped only at the installation root: the plugin
# has packages of its own named ``delivery`` and ``runtime`` that must be copied.
_SKIP = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".next",
    "target",
    "test-results",
}
_SKIP_ROOT = {
    "dist",
    "logs",
    "sources_raw",
    "dry_run_output",
    "runtime",
    "journal",
    "visual",
    "other",
    "landing",
    "crates",
    "delivery",
    "tasks",
    ".spec-editor",
    ".release-check",
}
_SETTLE_SECONDS = 20.0


def _ignore(dir_: str, names: list[str]) -> set[str]:
    skip = _SKIP | _SKIP_ROOT if Path(dir_) == ROOT else _SKIP
    return {
        n
        for n in names
        if n in skip or n.startswith(("mcp-8088.log", "methodology.yaml.bak"))
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rss_mb(pid: int) -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True
    )
    return int(out.stdout.strip() or 0) / 1024


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _copy_env(install: Path, state: Path, project: Path) -> dict[str, str]:
    """The environment of a process of the copy: its own state directory,
    registry and plugins, and no queue inherited from the live installation."""
    env = {k: v for k, v in os.environ.items() if k != "SPEC_EDITOR_QUEUE_URL"}
    env.update(
        {
            "SPEC_EDITOR_LOOP_STATE_DIR": str(state),
            "SPEC_EDITOR_HOME": str(state),
            "SPEC_EDITOR_PLUGINS_PATH": str(install / "plugins"),
            "SPEC_EDITOR_PROJECT": str(project),
        }
    )
    return env


def _backup_db(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with (
        sqlite3.connect(f"file:{src}?mode=ro", uri=True) as a,
        sqlite3.connect(dst) as b,
    ):
        a.backup(b)


def _isolate_config(install: Path) -> None:
    """Repoint the copy's ``local.yaml`` at the copy and switch off everything
    that acts outside it: the queue, the channels, the sweep, the workers."""
    f = install / "local.yaml"
    cfg = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    cfg["project_path"] = str(install)
    cfg.pop("queue_url", None)
    cfg.pop("channels", None)
    delivery = cfg.setdefault("delivery", {})
    delivery["engine"] = {**(delivery.get("engine") or {}), "auto": False}
    delivery["workers"] = {**(delivery.get("workers") or {}), "auto_start": False}
    f.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")


def measure(
    install: Path, project: Path, state: Path, timeout: float, log: Path
) -> tuple[float, float]:
    """Start one engine on ``project``; return (start seconds, RSS MB)."""
    port = _free_port()
    py = install / ".venv" / "bin" / "python"
    t0 = time.monotonic()
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [
                str(py) if py.exists() else sys.executable,
                "-m",
                "src.main",
                "mcp",
                "-p",
                str(project),
                "--transport",
                "http",
                "--port",
                str(port),
            ],
            cwd=install,
            env=_copy_env(install, state, project),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        while not _answers(port):
            if proc.poll() is not None or time.monotonic() - t0 > timeout:
                raise RuntimeError(
                    f"engine did not start (exit={proc.poll()}): {log.read_text()[-2000:]}"
                )
            time.sleep(0.05)
        started = time.monotonic() - t0
        if "Failed to load" in log.read_text(errors="replace"):
            raise RuntimeError(
                f"a plugin did not load, no engine to measure: see {log}"
            )
        # The hot window is folded after the port answers; sample until it settles.
        peak, deadline = 0.0, time.monotonic() + _SETTLE_SECONDS
        while time.monotonic() < deadline:
            peak = max(peak, _rss_mb(proc.pid))
            time.sleep(0.5)
        return started, peak
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _hot_days() -> int:
    from src.journal.reader import HOT_WINDOW_DAYS

    return HOT_WINDOW_DAYS


def _hot_events(install: Path) -> int:
    from src.journal.reader import hot_window_since

    with sqlite3.connect(install / "runtime" / "events.db") as db:
        return db.execute(
            "SELECT count(*) FROM journal_events WHERE ts >= ?", (hot_window_since(),)
        ).fetchone()[0]


def _raise_on_sigterm(signum: int, frame: object) -> None:
    raise SystemExit(
        128 + signum
    )  # unwinds through the finally that removes the temp dir


def _live_state_dir() -> Path:
    """The state directory of the live installation (one control record per machine)."""
    return (
        Path(os.environ.get("SPEC_EDITOR_LOOP_STATE_DIR") or "~/.spec-editor")
        .expanduser()
        .resolve()
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument(
        "--state-dir",
        type=Path,
        help="relative state directory inside the temporary copy (default: state)",
    )
    args = ap.parse_args()
    live = _live_state_dir()
    if args.state_dir is not None and args.state_dir.expanduser().resolve() == live:
        print(
            f"refusing to start: the state directory {live} is the live state directory; "
            f"a second engine would overwrite the control-loop and control-supervisor records",
            file=sys.stderr,
        )
        return 2
    if args.state_dir is not None and (
        args.state_dir.is_absolute()
        or ".." in args.state_dir.parts
        or args.state_dir == Path(".")
        or args.state_dir.parts[0]
        in {"install", "empty-project", "empty.log", "project.log"}
    ):
        print(
            "refusing to start: state directory conflict; --state-dir must name a "
            "separate directory inside the temporary copy",
            file=sys.stderr,
        )
        return 2
    signal.signal(signal.SIGTERM, _raise_on_sigterm)
    signal.signal(signal.SIGHUP, _raise_on_sigterm)
    tmp = Path(tempfile.mkdtemp(prefix="m0-measure-")).resolve()
    try:
        install = tmp / "install"
        shutil.copytree(ROOT, install, ignore=_ignore, symlinks=True)
        venv = ROOT / ".venv"
        if venv.exists():
            (install / ".venv").symlink_to(venv)
        _isolate_config(install)
        for name in ("events.db", "op_events.db"):
            if (ROOT / "runtime" / name).is_file():
                _backup_db(ROOT / "runtime" / name, install / "runtime" / name)
        state = tmp / (args.state_dir or "state")
        state.mkdir(parents=True, exist_ok=True)
        empty = tmp / "empty-project"
        empty.mkdir()
        subprocess.run(
            [
                sys.executable,
                "-m",
                "src.main",
                "init",
                "-p",
                str(empty),
                "--non-interactive",
                "-m",
                "waterfall",
            ],
            cwd=install,
            capture_output=True,
            check=True,
            env=_copy_env(install, state, empty),
        )
        e_t, e_m = measure(install, empty, state, args.timeout, tmp / "empty.log")
        p_t, p_m = measure(install, install, state, args.timeout, tmp / "project.log")
        n = _hot_events(install)
        print("M0 measurement of one engine process")
        print(f"date: {datetime.date.today().isoformat()}")
        print(f"state directory: {state}")
        print(
            f"conditions: {platform.platform()}, python {platform.python_version()}, "
            f"copy of the installation with a separate state directory, one engine process, "
            f"start = launch until the port answers, memory = peak RSS over "
            f"{_SETTLE_SECONDS:.0f} s after that, sweep thread and worker auto-start off, "
            f"journal hot window = {_hot_days()} days, {n} events, no projection snapshots"
        )
        print(f"empty project: memory {e_m:.0f} MB, start {e_t:.1f} s")
        print(
            f"this project (journal hot window): memory {p_m:.0f} MB, start {p_t:.1f} s"
        )
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
