"""Regression tests for engine_process child multiprocessing cleanup on os.execv."""

from __future__ import annotations

import signal

from src.mcp.engine_process import _reap_child_multiprocessing_workers


def test_reap_child_multiprocessing_workers_targets_only_own_mp_children() -> None:
    ps_output = "\n".join(
        [
            " 1001 84942 /proj/.venv/bin/python -c from multiprocessing.resource_tracker import main;main(31)",
            " 1002 84942 /proj/.venv/bin/python -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=1)",
            " 1003 84942 /proj/target/release/se-loop --project /proj --max-slots 25",
            " 1004   999 /proj/.venv/bin/python -c from multiprocessing.resource_tracker import main;main(99)",
        ]
    )
    calls: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        calls.append((pid, sig))
        if pid == 1001 and sig == 0:
            raise ProcessLookupError

    reaped = _reap_child_multiprocessing_workers(
        my_pid=84942,
        grace=0.05,
        ps_output=ps_output,
        kill=fake_kill,
    )

    assert reaped == [1001, 1002]
    assert (1001, signal.SIGTERM) in calls
    assert (1002, signal.SIGTERM) in calls
    assert (1002, signal.SIGKILL) in calls
    assert (1001, signal.SIGKILL) not in calls
    assert all(pid not in (1003, 1004) for pid, _ in calls)
