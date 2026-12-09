"""Repeat-call guard — an agent run that repeats itself gets told, then stopped.

Counts consecutive tool calls with the same tool name and the same
arguments. At the 3rd and the 5th identical call :meth:`RepeatCallGuard.observe`
queues a reminder for the run's next turn (:meth:`take_reminders`); at the
8th it marks the run as stopped for a loop and journals the reason once.
A loop stop is a stop of the run, not a failure of the task: the journal
event says so (``task_failure: false``) and :meth:`run_record` carries no
failure flag.

Nothing here raises: a journal that cannot be written is swallowed.


"""

from __future__ import annotations

import json
from typing import Any

from src.config import get_logger
from src.tracing import implements_module

implements_module("COM-1820")


logger = get_logger(__name__)

#: Identical consecutive calls at which the run gets a reminder.
REMINDER_AT: tuple[int, ...] = (3, 5)

#: Identical consecutive calls at which the run is stopped as a loop.
STOP_AT = 8

#: Journal kind written when a run is stopped as a loop.
LOOP_STOP_KIND = "run/loop_stopped"

#: Stop reason carried by the journal event and the run record.
LOOP_STOP_REASON = "loop"


class RepeatCallGuard:
    """Per-run guard over consecutive identical tool calls."""

    def __init__(self, *, role: str = "", run_id: str = "", task_id: str = "") -> None:
        self.role = role
        self.run_id = run_id
        self.task_id = task_id
        self.streak = 0
        self.stop_reason: str | None = None
        self._last: tuple[str, str] | None = None
        self._reminders: list[str] = []

    @property
    def stopped(self) -> bool:
        return self.stop_reason is not None

    def observe(self, tool: str, args: Any = None) -> bool:
        """Book one tool call; ``True`` while the run may go on."""
        if self.stopped:
            return False
        key = (tool, _canonical(args))
        self.streak = self.streak + 1 if key == self._last else 1
        self._last = key

        if self.streak in REMINDER_AT:
            self._reminders.append(
                f"Reminder: you have called {tool} with the same arguments "
                f"{self.streak} times in a row. Change the approach or "
                f"proceed with what you have."
            )
        if self.streak >= STOP_AT:
            self.stop_reason = LOOP_STOP_REASON
            self._journal(tool)
            return False
        return True

    def take_reminders(self) -> list[str]:
        """Reminders queued since the last call — for the run's next turn."""
        reminders, self._reminders = self._reminders, []
        return reminders

    def run_record(self) -> dict[str, Any]:
        return {
            "stop_reason": self.stop_reason,
            "repeat_streak": self.streak,
            "task_failed": False,
        }

    def _journal(self, tool: str) -> None:
        payload = {
            "role": self.role,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "tool": tool,
            "count": self.streak,
            "reason": LOOP_STOP_REASON,
            "task_failure": False,
        }
        logger.warning("run_loop_stopped", **payload)
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                LOOP_STOP_KIND,
                "warning",
                LOOP_STOP_KIND,
                payload,
                element_id="COM-1820",
                delivery=True,
                operation=LOOP_STOP_KIND,
                outcome="refused",
                duration_ms=0.0,
            )
        except Exception as exc:  # bookkeeping must not fail the run
            logger.warning("run_loop_journal_failed", error=str(exc))


def _canonical(args: Any) -> str:
    try:
        return json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(args)
