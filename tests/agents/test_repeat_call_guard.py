"""Tests for the repeat-call guard (COM-1820): ``src.llm.repeat_call_guard``."""

from __future__ import annotations

from unittest.mock import patch

from src.llm import repeat_call_guard as mod
from src.llm.repeat_call_guard import RepeatCallGuard


def test_repeat_call_guard_eight_identical_calls() -> None:
    guard = RepeatCallGuard(role="coder", run_id="r1", task_id="T-1")
    reminders: list[str] = []
    results: list[bool] = []

    with patch("src.tracing.emit_op_event") as emit:
        for _ in range(8):
            results.append(guard.observe("read_element", {"element_id": "COM-1"}))
            reminders.extend(guard.take_reminders())

    assert results == [True] * 7 + [False]
    assert len(reminders) == 2
    assert "3 times" in reminders[0] and "5 times" in reminders[1]
    assert guard.stop_reason == "loop"
    emit.assert_called_once()
    assert emit.call_args.args[0] == mod.LOOP_STOP_KIND
    assert emit.call_args.args[3]["reason"] == "loop"
    assert emit.call_args.args[3]["task_failure"] is False
    assert guard.run_record()["task_failed"] is False


def test_repeat_call_guard_different_call_resets_streak() -> None:
    guard = RepeatCallGuard()
    for _ in range(2):
        guard.observe("read_element", {"a": 1})
    guard.observe("read_element", {"a": 2})
    guard.observe("read_element", {"a": 1})

    assert guard.streak == 1
    assert guard.take_reminders() == []
    assert not guard.stopped
