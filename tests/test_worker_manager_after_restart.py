"""Workers survive a supervised restart — COM-170 point 4 (SRC-BUG-076).

The regression: after a supervised restart the child was rebuilt from
``argv[0]`` as ``python <root>/src/main.py``, which puts ``src/`` first on
``sys.path``. ``src/mcp`` then shadowed the ``mcp`` library the agent SDK
imports, so every worker WorkerManager brought up (auto-start or
``worker_start``) logged ``agent/start`` and immediately ``agent/end`` —
no heartbeat ever arrived.

These tests run a real supervisor against real child processes in a tree
laid out like the project (``src/__init__.py``, ``src/main.py`` and a
``src/mcp`` package that would shadow the library). The child's "worker"
does what a persistent worker does on start: journals ``agent/start``,
imports the ``mcp`` library, then journals ``agent/heartbeat`` — or, if the
import hits the shadow, ``worker_crashed`` + ``agent/end``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from src.mcp.restart import EXIT_OK, EXIT_RESTART
from src.mcp.supervisor import SUPERVISED_FLAG, _spawn, run_supervisor

pytest.importorskip("mcp")

#: COM-170 point 4: a worker that ends this soon after starting is the
#: regression, not a normal stop.
CRASH_WINDOW_SECONDS = 5.0

_PROBE_MAIN = textwrap.dedent(
    """
    import json, os, sys, threading, time

    EVENTS = os.environ["PROBE_EVENTS"]

    def emit(kind, **payload):
        with open(EVENTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {"kind": kind, "ts": time.time(), "pid": os.getpid(), **payload}
            ) + "\\n")

    def worker():
        emit("agent/start", role="coding")
        try:
            import mcp  # what the agent SDK imports on worker start
        except ImportError as exc:
            emit("worker_crashed", role="coding", error=str(exc))
            emit("agent/end", role="coding")
            return
        emit("agent/heartbeat", role="coding", mcp_file=mcp.__file__)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    # The first process asks to be restarted; the one after the restart
    # stops cleanly once its worker is up.
    previous = os.environ.get("SPEC_EDITOR_PREVIOUS_EXIT_CODE")
    sys.exit(0 if previous == "87" else 87)
    """
)


def _project_tree(root: Path) -> Path:
    """A tree shaped like the project: ``src/`` is a package whose own
    ``mcp`` subpackage must never stand in for the ``mcp`` library."""
    src = root / "src"
    (src / "mcp").mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "mcp" / "__init__.py").write_text(
        'raise ImportError("src/mcp shadowed the mcp library")\n', encoding="utf-8"
    )
    main = src / "main.py"
    main.write_text(_PROBE_MAIN, encoding="utf-8")
    return main


def _events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _assert_worker_alive(events: list[dict], src_dir: Path) -> None:
    starts = [e for e in events if e["kind"] == "agent/start"]
    assert starts, f"worker never started: {events}"
    start_ts = starts[0]["ts"]

    heartbeats = [e for e in events if e["kind"] == "agent/heartbeat"]
    assert heartbeats, f"worker sent no heartbeat: {events}"
    # The library, not the project's own src/mcp.
    assert not heartbeats[0]["mcp_file"].startswith(str(src_dir))

    early_ends = [
        e
        for e in events
        if e["kind"] in ("worker_crashed", "agent/end")
        and e["ts"] - start_ts < CRASH_WINDOW_SECONDS
    ]
    assert early_ends == [], f"agent/start followed by {early_ends}"


def test_worker_starts_and_heartbeats_after_supervised_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = _project_tree(tmp_path)
    events_file = tmp_path / "events.jsonl"
    # COM-170 point 3: the child inherits the parent's working directory.
    monkeypatch.chdir(tmp_path)
    commands: list[list[str]] = []

    def spawn(command: list[str], env: dict[str, str]) -> int:
        commands.append(list(command))
        return _spawn(command, env)

    # ``python -m src.main mcp --supervised``: argv[0] is the resolved
    # main.py, orig_argv still carries the ``-m``.
    result = run_supervisor(
        [str(main), "mcp", SUPERVISED_FLAG],
        orig_argv=[sys.executable, "-m", "src.main", "mcp", SUPERVISED_FLAG],
        base_env={**os.environ, "PROBE_EVENTS": str(events_file)},
        spawn=spawn,
    )

    assert result.exit_code == EXIT_OK
    assert result.codes == [EXIT_RESTART, EXIT_OK]
    assert commands == [[sys.executable, "-m", "src.main", "mcp"]] * 2

    events = _events(events_file)
    pids = list(dict.fromkeys(e["pid"] for e in events))
    assert len(pids) == 2, f"expected a process before and after restart: {events}"
    after_restart = [e for e in events if e["pid"] == pids[1]]
    _assert_worker_alive(after_restart, tmp_path / "src")


def test_script_launch_reproduces_the_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The launch shape COM-170 forbids (``python <root>/src/main.py``)
    # really does shadow the library: the same worker dies at once. Keeps
    # the test above honest — the probe can tell the two apart.
    main = _project_tree(tmp_path)
    events_file = tmp_path / "events.jsonl"
    monkeypatch.chdir(tmp_path)

    subprocess.run(
        [sys.executable, str(main), "mcp"],
        env={**os.environ, "PROBE_EVENTS": str(events_file)},
        check=False,
    )

    kinds = [e["kind"] for e in _events(events_file)]
    assert kinds == ["agent/start", "worker_crashed", "agent/end"]
