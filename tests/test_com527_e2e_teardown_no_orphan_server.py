"""COM-527: the e2e runner's process-group teardown leaves no orphan MCP
server process behind, on a normal run and on an aborted one.

``packages/e2e/processGroup.ts``'s ``killProcessGroup`` is what
``global-teardown.ts`` (normal exit) and the abort handlers installed by
``trackServerPid`` (SIGINT/SIGTERM/uncaughtException, registered in
``global-setup.ts``) both call. This exercises that function directly,
through Node's native TypeScript support, against a real detached process
group — the same shape ``global-setup.ts`` spawns a server in (its own
session, a child of its own) — for both paths.


"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from src.tracing import implements_module

implements_module("COM-527")


_REPO_ROOT = Path(__file__).resolve().parents[1]
_PROCESS_GROUP_TS = _REPO_ROOT / "packages" / "e2e" / "processGroup.ts"

if not _PROCESS_GROUP_TS.is_file():
    pytest.skip("packages/e2e is not part of this checkout", allow_module_level=True)


def _node_available() -> bool:
    try:
        result = subprocess.run(
            ["node", "--experimental-strip-types", "-e", "0"],
            capture_output=True,
        )
        return result.returncode == 0
    except FileNotFoundError:
        return False


if not _node_available():
    pytest.skip(
        "node with native TypeScript support is not available",
        allow_module_level=True,
    )


def _spawn_group(tmp_path: Path) -> tuple[subprocess.Popen, int, threading.Thread]:
    """A detached process group: a leader that spawns one child, both
    sleeping. Returns ``(leader, child_pid, reaper_thread)``."""
    child_pid_file = tmp_path / "child.pid"
    leader = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import subprocess, sys, time; from pathlib import Path; "
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                f"ready = Path({str(child_pid_file)!r}); "
                "draft = ready.with_suffix('.tmp'); "
                "draft.write_text(str(child.pid)); draft.replace(ready); "
                "time.sleep(60)"
            ),
        ],
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not child_pid_file.exists():
        time.sleep(0.05)
    if not child_pid_file.exists():
        from tests.installation_isolation import stop_process

        stop_process(leader, process_group=True)
        pytest.fail("leader never reported its child's pid")
    child_pid = int(child_pid_file.read_text().strip())
    # Reap the leader once it exits — this test harness is its parent (unlike
    # the real global-setup.ts, which is a detached process' *grandparent*
    # and never waits on it directly), and an un-reaped exited child stays a
    # zombie: still "alive" to `kill(pid, 0)`, which would make
    # `killProcessGroup`'s exit-poll loop hang forever.
    reaper = threading.Thread(target=leader.wait, daemon=True)
    reaper.start()
    return leader, child_pid, reaper


def _kill_process_group(pid: int) -> None:
    script = (
        "import('./processGroup.ts').then(m => m.killProcessGroup("
        f"{pid})).then(() => process.exit(0));"
    )
    result = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", script],
        cwd=_PROCESS_GROUP_TS.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def _wait_gone(pid: int, create_time: float, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            proc = psutil.Process(pid)
            if proc.create_time() != create_time or not proc.is_running():
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.1)
    return False


def test_no_orphan_server_after_normal_teardown(tmp_path: Path) -> None:
    from tests.installation_isolation import stop_process

    leader, child_pid, reaper = _spawn_group(tmp_path)
    leader_pid = leader.pid
    try:
        leader_create_time = psutil.Process(leader_pid).create_time()
        child_create_time = psutil.Process(child_pid).create_time()

        _kill_process_group(leader_pid)

        assert _wait_gone(leader_pid, leader_create_time), "leader survived teardown"
        assert _wait_gone(child_pid, child_create_time), (
            "child survived teardown — reparented instead of killed"
        )
        for pid in (leader_pid, child_pid):
            if psutil.pid_exists(pid):
                assert psutil.Process(pid).ppid() != 1, (
                    f"pid {pid} was orphaned onto init"
                )
    finally:
        stop_process(leader, process_group=True)
        reaper.join(timeout=5)


def test_e2e_teardown_kills_aborted_run_group_too(tmp_path: Path) -> None:
    """Same group shape, but simulating the abort path: teardown runs before
    the leader would otherwise have exited on its own (an interrupted run),
    not after a clean exit."""
    from tests.installation_isolation import stop_process

    leader, child_pid, reaper = _spawn_group(tmp_path)
    leader_pid = leader.pid
    try:
        leader_create_time = psutil.Process(leader_pid).create_time()
        child_create_time = psutil.Process(child_pid).create_time()

        assert psutil.pid_exists(leader_pid) and psutil.pid_exists(child_pid), (
            "the group should still be running before the simulated abort"
        )

        _kill_process_group(leader_pid)

        assert _wait_gone(leader_pid, leader_create_time)
        assert _wait_gone(child_pid, child_create_time)
        for pid in (leader_pid, child_pid):
            if psutil.pid_exists(pid):
                assert psutil.Process(pid).ppid() != 1
    finally:
        stop_process(leader, process_group=True)
        reaper.join(timeout=5)
