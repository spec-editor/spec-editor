"""Shared test utilities — used by engine, agents, and tools.

Extracted from WorkflowEngine and AgentWorker to eliminate duplication.
"""

import os
import shutil
import signal
import subprocess as _sp
from pathlib import Path

from src.tracing import verifies

_KILL_GRACE_S = 3.0


def _terminate_group(pgid: int, grace: float = _KILL_GRACE_S) -> None:
    """SIGTERM the whole group, wait ``grace`` seconds, SIGKILL what is left."""
    import time

    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


@verifies("COM-799")
def run_task_command(
    cmd: list[str], cwd: str, timeout: float
) -> "_sp.CompletedProcess[str]":
    """Run ``cmd`` as leader of its own process group and end the group with it.


    The whole group gets SIGTERM, a grace period, then SIGKILL on finish,
    timeout (``TimeoutExpired`` is re-raised) or cancel (any BaseException).
    """
    proc = _sp.Popen(
        cmd,
        stdout=_sp.PIPE,
        stderr=_sp.PIPE,
        text=True,
        cwd=cwd,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        _terminate_group(proc.pid)
        proc.communicate()
        raise
    _terminate_group(proc.pid)
    return _sp.CompletedProcess(cmd, proc.returncode, out, err)


def python_command() -> str:
    """``python``, or ``python3`` when only that is on PATH."""
    return "python" if shutil.which("python") else "python3"


def run_pytest(test_file: Path, cwd: str, timeout: int = 120) -> tuple[bool, str]:
    """Run pytest on a single test file.

    Returns (passed: bool, output: str) where output contains
    stdout+stderr trimmed to 2000 chars for use in failure notes.
    """
    try:
        tr = run_task_command(
            [
                python_command(),
                "-m",
                "pytest",
                str(test_file),
                "-q",
                "--tb=short",
                "--no-header",
            ],
            cwd=cwd,
            timeout=timeout,
        )
        output = (tr.stdout + "\n" + tr.stderr).strip()
        # Trim but keep the important parts (first + last lines)
        if len(output) > 2000:
            output = output[:1500] + "\n...\n" + output[-500:]
        return tr.returncode == 0, output
    except _sp.TimeoutExpired:
        return False, f"Test timed out after {timeout}s"
    except Exception as exc:
        return False, f"Test runner error: {exc}"


def find_test_file(leaf_id: str) -> Path | None:
    """Find the test file for a leaf element by naming convention.

    Looks for ``tests/test_{leaf_lower}_*.py`` (e.g. NFR-001 → test_nfr001_*).
    """
    if not leaf_id:
        return None
    prefix = leaf_id.lower().replace("-", "")
    tests_dir = Path("tests")
    if not tests_dir.is_dir():
        return None
    for f in sorted(tests_dir.glob(f"test_{prefix}_*.py")):
        return f
    for f in sorted(tests_dir.glob(f"test_{prefix}.py")):
        return f
    return None
