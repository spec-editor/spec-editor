"""Deterministic validation of a WBS task's code instructions.

A task that names a code ``path`` must also say WHAT to change in that
file and WHICH existing function/method/class to extend or replace (or,
for a new artefact, next to which existing unit of code it appears) —
otherwise a coding agent gets a file to open and nothing telling it where
in that file the change belongs. Both fields are free text filled in by
the planner alongside ``path``/``ac_ref``; this module only checks that
neither is empty for a task that names code, the same "reject the whole
plan with every offending task named" shape
the delivery extension's task path validator uses for ``path``
itself.

A task with no ``path`` at all does not "mention code" for this check —
the delivery extension's task path validation
already rejects a missing path on its own; this module only adds the two
extra fields once a path is present.

Pure and deterministic: reads the task dicts, writes nothing.

@implements COM-444
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field


class InvalidTaskInstructions(BaseModel):
    """One task whose code instructions are incomplete: it names a
    ``path`` but is missing ``what_to_change`` and/or ``code_target``."""

    task_id: str
    missing_what_to_change: bool = False
    missing_code_target: bool = False

    @property
    def text(self) -> str:
        missing = []
        if self.missing_what_to_change:
            missing.append("what_to_change")
        if self.missing_code_target:
            missing.append("code_target")
        return f"{self.task_id}: missing {', '.join(missing)}"


def format_invalid_instructions(invalid: list[InvalidTaskInstructions]) -> str:
    """Every hint in one block, in task order."""
    return "; ".join(entry.text for entry in invalid)


def _is_blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def validate_task_instructions(
    tasks: list[dict[str, Any]],
) -> list[InvalidTaskInstructions]:
    """Every task naming a code ``path`` whose ``what_to_change`` and/or
    ``code_target`` is missing or blank.

    A task with no ``path`` at all is not reported here — a missing path
    is the delivery extension's task path validation's
    own rejection, not this module's.

    @implements COM-444
    """
    rejected: list[InvalidTaskInstructions] = []
    for task in tasks:
        raw_path = task.get("path")
        if _is_blank(raw_path):
            continue
        task_id = str(task.get("id") or "<no id>")
        missing_what = _is_blank(task.get("what_to_change"))
        missing_target = _is_blank(task.get("code_target"))
        if missing_what or missing_target:
            rejected.append(
                InvalidTaskInstructions(
                    task_id=task_id,
                    missing_what_to_change=missing_what,
                    missing_code_target=missing_target,
                )
            )
    return rejected


# Matches a Markdown heading of the Russian "Устройство" ("Design") section.
_DESIGN_HEADING = re.compile(r"^#+\s*Устройство\b.*$", re.MULTILINE)
# Matches a numbered point such as "1. ..." or "2) ...".
_NUMBERED_POINT = re.compile(r"^\s*(\d+)[.)]\s+\S", re.MULTILINE)


def design_points(content: str) -> list[str]:
    """``"Устройство п.N"`` for every numbered point of ``content``'s
    «Устройство» section (up to the next heading); empty when the section
    is absent.

    @implements COM-707
    """
    heading = _DESIGN_HEADING.search(content or "")
    if heading is None:
        return []
    section = content[heading.end():]
    next_heading = re.search(r"^#+\s", section, re.MULTILINE)
    if next_heading is not None:
        section = section[: next_heading.start()]
    return [f"Устройство п.{n}" for n in _NUMBERED_POINT.findall(section)]


def validate_design_refs(
    tasks: list[dict[str, Any]],
    design_points: list[str],
) -> list[str]:
    """Ids of the tasks of a ``design_required`` source's plan whose
    ``code_target`` references none of ``design_points`` — the points of the
    affected COM's «Устройство» section. In addition to
    :func:`validate_task_instructions`, not instead of it.

    @implements COM-707
    """
    points = [p.strip() for p in design_points if isinstance(p, str) and p.strip()]
    offending: list[str] = []
    for task in tasks:
        target = task.get("code_target")
        if _is_blank(target) or not any(p in target for p in points):
            offending.append(str(task.get("id") or "<no id>"))
    return offending
