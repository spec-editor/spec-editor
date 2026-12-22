"""Shared coding-run limits and the one coder stop policy, independent of
model vendor and transport.

The limit values are declared once, in ``CodingConfig``; nothing here has a
default of its own.
"""

import json
import math
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.tracing import implements

_CHECK_RUN_MULTIPLIER = 3.0
_SEARCH_RUN_MULTIPLIER = 4.0
_BASE_RUN_OVERHEAD_S = 120.0
_SECONDS_PER_FILE = 45.0
_SECONDS_PER_CRITERION = 30.0
_PERCENTILE_HEADROOM = 1.25
_FINISHED_OUTCOMES = frozenset({"success", "ok", "completed"})


def is_git_workspace(root: Path) -> bool:
    """Whether ``root`` is inside a git work tree."""
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and probe.stdout.strip() == b"true"


@dataclass(frozen=True)
class CodingRunLimits:
    max_turns: int
    stall_turns: int
    stall_turns_before_first_edit: int
    repeat_limit: int
    cost_budget_usd: float
    refusals_limit: int


class CodingRunStoppedError(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"Coding run stopped: {detail or reason}")


@implements("COM-1464", note="count identical calls with identical results.")
class CompletedToolCalls:
    """

    Edit events clear the counts; pending calls from an earlier edit generation
    cannot contribute when their results arrive.
    """

    def __init__(self) -> None:
        self.generation = 0
        self.counts: dict[str, int] = {}

    def clear(self) -> None:
        self.generation += 1
        self.counts.clear()

    def record(self, tool: str, inputs: Any, result: Any) -> bool:
        """Record a completed tool call; return ``True`` if this observation is new."""
        evidence = json.dumps(
            {"tool": tool, "call": inputs, "result": result},
            sort_keys=True,
            default=str,
        )
        count = self.counts.get(evidence, 0) + 1
        self.counts[evidence] = count
        return count == 1

    @property
    def most_repeated(self) -> tuple[str, int]:
        return max(self.counts.items(), key=lambda item: item[1], default=("", 0))


@implements("COM-1464", note="coder-shell refusals are never repeats.")
def is_shell_refusal(text: str) -> bool:
    """"""
    return "refused" in text.lower() and bool(
        re.search(
            r"redirect path|write to|unset variable|variable is not set", text, re.I
        )
    )


@dataclass(frozen=True)
class ComputedCoderRunLimits:
    """Per-task coder run limits computed before launch."""

    timeout_seconds: int
    limits: CodingRunLimits
    estimated_need_seconds: float
    exceeds_time_bound: bool
    class_key: str | None = None
    check_duration_s: float | None = None
    file_count: int = 0
    criteria_count: int = 0
    class_duration_percentile_s: float | None = None
    class_turns_percentile: float | None = None


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, int(math.ceil(pos)))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _task_attr(task: Any, *names: str) -> Any:
    for name in names:
        if isinstance(task, Mapping):
            if name in task and task[name] is not None:
                return task[name]
        else:
            val = getattr(task, name, None)
            if val is not None:
                return val
    return None


def _task_class_key_of(task: Any) -> str | None:
    ck = _task_attr(task, "class_key")
    if ck is not None:
        return str(ck)
    role = _task_attr(task, "role")
    task_class = _task_attr(task, "task_class")
    if role is not None and task_class is not None:
        from src.task_data.task_class import class_key as build_class_key

        return build_class_key(str(role), task_class)
    return None


@implements("COM-2919")
def compute_coder_run_limits(
    base_limits: CodingRunLimits,
    *,
    timeout_bound_s: int,
    check_duration_s: float | None = None,
    search_duration_s: float | None = None,
    file_count: int = 0,
    criteria_count: int = 0,
    task_class_key: str | None = None,
    finished_tasks: Sequence[Any] = (),
    percentile: float = 0.90,
) -> ComputedCoderRunLimits:
    """Derive time and turn limits from task measurements and same-class history.

    Configured constants in ``base_limits`` and ``timeout_bound_s`` stay as the
    fallback when no measurement exists yet and as the upper cap. Code base size
    enters only via measured durations (``check_duration_s``, ``search_duration_s``).
    """
    class_durations_s: list[float] = []
    class_turns: list[float] = []
    class_turns_before_edit: list[float] = []
    class_turns_after_edit: list[float] = []

    for task in finished_tasks:
        outcome = _task_attr(task, "outcome")
        if outcome is not None and str(outcome).lower() not in _FINISHED_OUTCOMES:
            continue
        if task_class_key is not None:
            ck = _task_class_key_of(task)
            if ck != task_class_key:
                continue
        dur = _task_attr(task, "duration_seconds", "duration_s")
        if dur is None:
            dur_ms = _task_attr(task, "duration_ms")
            if isinstance(dur_ms, (int, float)) and dur_ms > 0:
                dur = float(dur_ms) / 1000.0
        if isinstance(dur, (int, float)) and dur > 0:
            class_durations_s.append(float(dur))

        turns = _task_attr(task, "turns", "num_turns")
        if isinstance(turns, (int, float)) and turns > 0:
            class_turns.append(float(turns))

        before_edit = _task_attr(task, "turns_before_first_edit")
        if isinstance(before_edit, (int, float)) and before_edit > 0:
            class_turns_before_edit.append(float(before_edit))

        after_edit = _task_attr(task, "turns_after_edit", "stall_turns_after_edit")
        if isinstance(after_edit, (int, float)) and after_edit > 0:
            class_turns_after_edit.append(float(after_edit))

    class_dur_p = _percentile(class_durations_s, percentile)
    class_turns_p = _percentile(class_turns, percentile)
    before_edit_p = _percentile(class_turns_before_edit, percentile)
    after_edit_p = _percentile(class_turns_after_edit, percentile)

    has_scope_or_check = (
        (check_duration_s is not None and check_duration_s > 0)
        or (search_duration_s is not None and search_duration_s > 0)
        or file_count > 0
        or criteria_count > 0
    )
    scope_need_s = 0.0
    if has_scope_or_check:
        scope_need_s = (
            _BASE_RUN_OVERHEAD_S
            + max(0.0, float(check_duration_s or 0.0)) * _CHECK_RUN_MULTIPLIER
            + max(0.0, float(search_duration_s or 0.0)) * _SEARCH_RUN_MULTIPLIER
            + max(0, int(file_count)) * _SECONDS_PER_FILE
            + max(0, int(criteria_count)) * _SECONDS_PER_CRITERION
        )
    class_need_s = (
        class_dur_p * _PERCENTILE_HEADROOM if class_dur_p is not None else 0.0
    )

    if not has_scope_or_check and class_dur_p is None:
        estimated_need_s = float(timeout_bound_s)
        computed_timeout_s = int(timeout_bound_s)
    else:
        estimated_need_s = max(scope_need_s, class_need_s)
        computed_timeout_s = max(
            1, min(int(timeout_bound_s), math.ceil(estimated_need_s))
        )

    if before_edit_p is not None:
        stall_before = max(
            1,
            min(
                base_limits.stall_turns_before_first_edit,
                math.ceil(before_edit_p * _PERCENTILE_HEADROOM),
            ),
        )
    elif class_turns_p is not None:
        stall_before = max(
            1,
            min(
                base_limits.stall_turns_before_first_edit,
                math.ceil(class_turns_p),
            ),
        )
    else:
        stall_before = base_limits.stall_turns_before_first_edit

    if after_edit_p is not None:
        stall_after = max(
            1,
            min(
                base_limits.stall_turns,
                math.ceil(after_edit_p * _PERCENTILE_HEADROOM),
            ),
        )
    elif class_turns_p is not None:
        stall_after = max(
            1,
            min(
                base_limits.stall_turns,
                math.ceil(class_turns_p * 0.75),
            ),
        )
    else:
        stall_after = base_limits.stall_turns

    if base_limits.max_turns > 0 and class_turns_p is not None:
        max_turns = min(
            base_limits.max_turns,
            max(stall_before, math.ceil(class_turns_p * 1.5)),
        )
    else:
        max_turns = base_limits.max_turns

    computed_limits = CodingRunLimits(
        max_turns=max_turns,
        stall_turns=stall_after,
        stall_turns_before_first_edit=stall_before,
        repeat_limit=base_limits.repeat_limit,
        cost_budget_usd=base_limits.cost_budget_usd,
        refusals_limit=base_limits.refusals_limit,
    )
    return ComputedCoderRunLimits(
        timeout_seconds=computed_timeout_s,
        limits=computed_limits,
        estimated_need_seconds=estimated_need_s,
        exceeds_time_bound=estimated_need_s > float(timeout_bound_s),
        class_key=task_class_key,
        check_duration_s=check_duration_s,
        file_count=int(file_count),
        criteria_count=int(criteria_count),
        class_duration_percentile_s=class_dur_p,
        class_turns_percentile=class_turns_p,
    )


@implements("COM-1464")
def limit_stop_payload(
    reason: str,
    limits: CodingRunLimits,
    *,
    timeout_seconds: int | None = None,
    had_edit: bool = False,
    activity: str = "",
    detail: str = "",
    turns: int | None = None,
    files_changed: int | None = None,
) -> dict[str, Any]:
    """Structured journal payload for any coder limit stop."""
    if reason == "timeout":
        limit_name: str = "timeout_seconds"
        computed_limit: Any = timeout_seconds
    elif reason == "stall":
        limit_name = "stall_turns" if had_edit else "stall_turns_before_first_edit"
        computed_limit = (
            limits.stall_turns if had_edit else limits.stall_turns_before_first_edit
        )
    elif reason == "repeat":
        limit_name = "repeat_limit"
        computed_limit = limits.repeat_limit
    elif reason == "budget":
        limit_name = "cost_budget_usd"
        computed_limit = limits.cost_budget_usd
    elif reason == "refused":
        limit_name = "refusals_limit"
        computed_limit = limits.refusals_limit
    elif reason == "turn_limit":
        limit_name = "max_turns"
        computed_limit = limits.max_turns
    else:
        limit_name = reason
        computed_limit = None

    payload: dict[str, Any] = {
        "reason": reason,
        "limit": limit_name,
        "computed_limit": computed_limit,
        "activity": activity or detail or reason,
        "detail": detail,
    }
    if turns is not None:
        payload["turns"] = turns
    if files_changed is not None:
        payload["files_changed"] = files_changed
    return payload


@implements("COM-1464", note="@implements COM-1464")
def check_run_limits(
    limits: CodingRunLimits,
    *,
    turns: int,
    last_edit_turn: int | None,
    repeats: int,
    refusals: int,
    cost_usd: float | None,
    repeat_evidence: str = "",
    last_progress_turn: int | None = None,
) -> tuple[str, str] | None:
    """The only coder stop policy: ``(reason, detail)`` or ``None`` to go on.

    Fed by the run's turn, usage, progress and edit events by every coding
    backend; none keeps a limit check of its own.
    """
    if refusals >= limits.refusals_limit:
        return "refused", f"{refusals} tool calls were refused"
    if repeats >= limits.repeat_limit:
        return (
            "repeat",
            f"loop suspected: {repeat_evidence or 'a call'} repeated {repeats}×",
        )
    if (
        limits.cost_budget_usd
        and cost_usd is not None
        and cost_usd > limits.cost_budget_usd
    ):
        return "budget", (
            f"cumulative cost ${cost_usd:.2f} exceeded budget "
            f"${limits.cost_budget_usd:.2f}"
        )
    if limits.max_turns and turns >= limits.max_turns:
        return "turn_limit", f"turn limit ({limits.max_turns}) reached"
    if last_edit_turn is None:
        idle_turns = (
            turns - last_progress_turn if last_progress_turn is not None else turns
        )
        if idle_turns >= limits.stall_turns_before_first_edit:
            return "stall", (
                f"no file edits after {limits.stall_turns_before_first_edit} turns"
            )
    else:
        anchor_turn = (
            max(last_edit_turn, last_progress_turn)
            if last_progress_turn is not None
            else last_edit_turn
        )
        if turns - anchor_turn >= limits.stall_turns:
            return "stall", f"no file edits in the last {limits.stall_turns} turns"
    return None


@implements("COM-1464")
def stopped_result(
    reason: str, detail: str, files_changed: list[str], **extra: Any
) -> dict[str, Any]:
    """The partial-result shape of a stopped run, the same for every backend."""
    message = f"stopped: {detail or reason}"
    return {
        "status": "ok" if files_changed else "failed",
        "subtype": f"stopped_{reason}",
        "warning": message if files_changed else "",
        "error": "" if files_changed else message,
        "files_changed": files_changed,
        **extra,
    }
