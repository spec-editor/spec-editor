"""What a coder run is given: model element ids, not just a goal text.

A coding task points at the requirements it implements
(:class:`CoderTask.element_ids`) and the run reads those elements — and
their acceptance criteria — through the read-only spec-editor MCP tool
``read_element`` *before* any code is touched
(:func:`read_task_elements`). The result is
:class:`CoderTaskContext`: the prompt block the coder starts from, and
the verdict on whether every id named by the task was actually readable.

An id that can't be read is never swallowed: :meth:`CoderTaskContext.run_result`
comes back with ``status="failed"`` and names the offending ids, so the
run says "I could not read COM-155" instead of quietly coding from the
goal sentence alone (COM-155).

Every ``read_element`` call goes through the run's call log when one is
given, so the pre-flight reads are counted, priced and budgeted exactly
like any other tool call (:mod:`src.llm.tool_call_log`, COM-156/COM-157).


"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-155")


#: ``status`` of a run whose task named an element the model wouldn't give
#: back — the explicit failure COM-155 asks for.
ELEMENTS_UNREADABLE = "coder task elements unreadable"

#: Read-only tool every element of the task is fetched with.
READ_TOOL = "read_element"


def _clean_ids(element_ids: Iterable[str]) -> tuple[str, ...]:
    """Element ids in the order given, blanks dropped, no duplicates."""
    seen: dict[str, None] = {}
    for raw in element_ids:
        text = str(raw or "").strip()
        if text:
            seen.setdefault(text, None)
    return tuple(seen)


@dataclass(frozen=True)
class CoderTask:
    """One coding task: the goal *and* the model elements it implements."""

    goal: str
    element_ids: tuple[str, ...] = ()
    task_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "element_ids", _clean_ids(self.element_ids))


@dataclass(frozen=True)
class ElementRead:
    """One ``read_element`` result: the element, or why it isn't there."""

    element_id: str
    title: str = ""
    content: str = ""
    acceptance: tuple[Mapping[str, Any], ...] = ()
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass(frozen=True)
class CoderTaskContext:
    """The task's elements as read from the model, and the verdict on them."""

    task: CoderTask
    reads: tuple[ElementRead, ...] = field(default_factory=tuple)

    @property
    def unreadable(self) -> tuple[str, ...]:
        """Ids the task named that ``read_element`` would not return."""
        return tuple(read.element_id for read in self.reads if not read.ok)

    @property
    def complete(self) -> bool:
        """``True`` when every id the task named was read."""
        return not self.unreadable

    def prompt_block(self) -> str:
        """The element text the coder starts from — ids, bodies, criteria.

        Unreadable ids are in here too, named as such: the coder has to
        report them, not work around them.
        """
        lines = [f"## Task elements ({len(self.reads)})"]
        for read in self.reads:
            if not read.ok:
                lines.append(f"\n### {read.element_id} — UNREADABLE: {read.error}")
                continue
            lines.append(f"\n### {read.element_id} {read.title}".rstrip())
            if read.content:
                lines.append(read.content.strip())
            if read.acceptance:
                lines.append("Acceptance criteria:")
                lines.extend(_criterion_lines(read.acceptance))
        return "\n".join(lines)

    def run_result(self, **extra: Any) -> dict[str, Any]:
        """This pre-flight's contribution to the run record.

        ``status`` is ``"failed"`` with ``unreadable_element_ids`` filled in
        when an id of the task could not be read — the run reports that
        instead of coding from the goal text alone (COM-155).
        """
        result: dict[str, Any] = {
            "task_id": self.task.task_id,
            "element_ids": list(self.task.element_ids),
            "elements_read": [read.element_id for read in self.reads if read.ok],
            "unreadable_element_ids": list(self.unreadable),
            "status": "ok" if self.complete else "failed",
        }
        if not self.complete:
            result["reason"] = (
                f"{ELEMENTS_UNREADABLE}: {', '.join(self.unreadable)} — "
                f"the run did not start from the goal text alone."
            )
        result.update(extra)
        return result


@implements("COM-670")
def compose_coder_brief(goal: str, acceptance_commands: Iterable[str]) -> str:
    """The coder's task brief: the goal plus every acceptance command verbatim.

    The commands are copied word for word; the coder's tests must be
    selected by exactly those commands and filters (``-k`` included), the
    coder runs each one before reporting done, and a command that selects
    0 tests counts as failed.


    """
    commands = [str(c).strip() for c in acceptance_commands if str(c or "").strip()]
    lines = [str(goal).strip()]
    if commands:
        lines.append("\n## Acceptance commands (verbatim)")
        lines.extend(f"- `{command}`" for command in commands)
        lines.append(
            "\nThe tests you write must be selected by exactly these commands "
            "and filters (including -k). Run each command yourself before "
            "reporting done; a command that selects 0 tests counts as failed."
        )
    lines.append(
        "\n## Naming rules\n"
        "For behaviour that already exists, the code's symbol name wins over "
        "a model name. Do not rename or remove an existing public symbol "
        "unless the task asks for it."
    )
    return "\n".join(lines)


#: pytest's exit code when every collected test was deselected / none found.
PYTEST_NO_TESTS_SELECTED = 5

#: Journal kind written when a task is sent back to its coder (COM-671).
REDISPATCHED_KIND = "task/redispatched"


@implements("COM-671")
def redispatch_no_tests_selected(
    goal: str,
    command: str,
    exit_code: int,
    pytest_output: str,
    *,
    redispatched: bool,
    task_id: str = "",
    coder: str = "",
    acceptance_commands: Iterable[str] = (),
    project_path: Any = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Decide what a guard refusal because of 0 selected tests leads to.

    First refusal (``redispatched=False``): the task goes once to the same
    coder (``action="redispatch"``) with ``brief`` carrying the acceptance
    command verbatim and the pytest output, and the redispatch and its
    reason are written to the journal. A repeat (``redispatched=True``), or
    any other failure, is a normal guard refusal (``action="refuse"``).


    """
    if exit_code != PYTEST_NO_TESTS_SELECTED or redispatched:
        return {"action": "refuse", "task_id": task_id}
    reason = f"acceptance command selected 0 tests (pytest exit {exit_code})"
    brief = compose_coder_brief(goal, [*acceptance_commands, command])
    brief += (
        f"\n\n## Previous attempt: {reason}\n"
        f"Command: `{str(command).strip()}`\n"
        f"pytest output:\n{str(pytest_output).strip()}"
    )
    from src.tracing import emit_op_event

    emit_op_event(
        REDISPATCHED_KIND,
        "info",
        REDISPATCHED_KIND,
        {"task_id": task_id, "coder": coder, "command": command, "reason": reason},
        project_path=project_path,
        run_id=run_id,
        elements=[task_id] if task_id else [],
        element_id="COM-671",
        delivery=True,
        operation=REDISPATCHED_KIND,
        outcome="ok",
    )
    return {"action": "redispatch", "task_id": task_id, "coder": coder, "brief": brief}


#: Journal kind written when a coder result is refused for unnamed added files.
UNNAMED_FILES_KIND = "task/unnamed_files_refused"


@implements("COM-677")
def refuse_unnamed_added_files(
    added_files: Iterable[str],
    named_files: Iterable[str],
    max_unnamed: int,
    *,
    task_id: str = "",
    coder: str = "",
    project_path: Any = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Refuse a coder result that adds more than ``max_unnamed`` unnamed files.

    Added files the task never named are counted; above ``max_unnamed`` the
    result is not done (``action="refuse"``, ``next_task_allowed=False``) and
    the extra files are written to the journal. Otherwise ``action="accept"``.


    """
    named = {str(f).strip() for f in named_files}
    unnamed = sorted({str(f).strip() for f in added_files} - named - {""})
    if len(unnamed) <= max_unnamed:
        return {"action": "accept", "task_id": task_id, "unnamed_files": unnamed}
    from src.tracing import emit_op_event

    emit_op_event(
        UNNAMED_FILES_KIND,
        "info",
        UNNAMED_FILES_KIND,
        {"task_id": task_id, "coder": coder, "limit": max_unnamed, "files": unnamed},
        project_path=project_path,
        run_id=run_id,
        elements=[task_id] if task_id else [],
        element_id="COM-677",
        delivery=True,
        operation=UNNAMED_FILES_KIND,
        outcome="ok",
    )
    return {
        "action": "refuse",
        "task_id": task_id,
        "next_task_allowed": False,
        "unnamed_files": unnamed,
        "reason": f"{len(unnamed)} unnamed added files exceed the limit of {max_unnamed}",
    }


#: Journal kind written when a coder result is refused for lost public names.
PUBLIC_NAMES_KIND = "task/public_names_removed"


def _public_names(source: str) -> set[str]:
    """Top-level public names of a Python module (``__all__`` wins when set)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names: set[str] = set()
    exported: set[str] | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "__all__" and node.value is not None:
                    try:
                        exported = {str(v) for v in ast.literal_eval(node.value)}
                    except (ValueError, TypeError):
                        pass
                else:
                    names.add(target.id)
    if exported is not None:
        return exported
    return {n for n in names if not n.startswith("_")}


@implements("COM-2352")
def check_public_names_preserved(
    before: Mapping[str, str],
    after: Mapping[str, str],
    instructions: str = "",
    *,
    importers: Callable[[str], Iterable[str]] | None = None,
    task_id: str = "",
    coder: str = "",
    project_path: Any = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Task-done gate: no public name of a changed module may vanish unasked.

    ``before`` and ``after`` map the changed modules' paths to their source
    text. A public name present before and missing after (removed or
    renamed) passes only when ``instructions`` — the task's brief — names it;
    otherwise the task goes back to the coder (``action="refuse"``) with the
    modules that still import each lost name (``importers(path)``) and the
    event is written to the journal. Otherwise ``action="accept"``.


    """
    asked = lambda name: re.search(rf"\b{re.escape(name)}\b", instructions) is not None
    removed: dict[str, list[str]] = {}
    for path, source in before.items():
        if path not in after:
            missing = _public_names(source)
        else:
            missing = _public_names(source) - _public_names(after[path])
        lost = sorted(n for n in missing if not asked(n))
        if lost:
            removed[path] = lost
    if not removed:
        return {"action": "accept", "task_id": task_id, "removed": {}}
    imported_by = {
        path: sorted({str(m) for m in importers(path)}) if importers else []
        for path in removed
    }
    from src.tracing import emit_op_event

    emit_op_event(
        PUBLIC_NAMES_KIND,
        "info",
        PUBLIC_NAMES_KIND,
        {
            "task_id": task_id,
            "coder": coder,
            "removed": removed,
            "imported_by": imported_by,
        },
        project_path=project_path,
        run_id=run_id,
        elements=[task_id] if task_id else [],
        element_id="COM-2352",
        delivery=True,
        operation=PUBLIC_NAMES_KIND,
        outcome="ok",
    )
    return {
        "action": "refuse",
        "task_id": task_id,
        "next_task_allowed": False,
        "removed": removed,
        "imported_by": imported_by,
        "reason": "public names removed or renamed without instruction: "
        + "; ".join(f"{p}: {', '.join(n)}" for p, n in removed.items()),
    }


def _criterion_lines(acceptance: Iterable[Mapping[str, Any]]) -> list[str]:
    """One ``- AC-n (kind): expected`` line per acceptance criterion."""
    lines = []
    for criterion in acceptance:
        if not isinstance(criterion, Mapping):
            lines.append(f"- {criterion}")
            continue
        head = str(criterion.get("id") or "AC").strip()
        kind = str(criterion.get("kind") or "").strip()
        body = str(criterion.get("expected") or criterion.get("text") or "").strip()
        command = str(criterion.get("command") or "").strip()
        label = f"- {head} ({kind})" if kind else f"- {head}"
        lines.append(f"{label}: {body}" if body else label)
        if command:
            lines.append(f"  command: {command}")
    return lines


def _as_read(element_id: str, payload: Any) -> ElementRead:
    """One ``read_element`` payload as an :class:`ElementRead`.

    The tool answers either an element dump or ``{"error": ...}``; anything
    else (``None``, a refusal string — e.g. the tool-budget refusal) counts
    as unreadable too, which is the whole point of checking.
    """
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if error:
            return ElementRead(element_id=element_id, error=str(error))
        acceptance = payload.get("acceptance") or ()
        if isinstance(acceptance, Mapping):  # a single criterion, not a list
            acceptance = [acceptance]
        return ElementRead(
            element_id=element_id,
            title=str(payload.get("title") or ""),
            content=str(payload.get("content") or ""),
            acceptance=tuple(acceptance),
        )
    if payload is None:
        return ElementRead(element_id=element_id, error="no result")
    return ElementRead(element_id=element_id, error=str(payload))


def read_task_elements(
    task: CoderTask,
    read_element: Callable[[str], Any],
    *,
    call_log: Any = None,
) -> CoderTaskContext:
    """Read every element the task names, before a line of code is touched.

    ``read_element`` is the read-only MCP tool, called once per id.
    ``call_log`` — a :class:`~src.llm.tool_call_log.RunCallLog` — books each
    call into the run's call log (COM-156); without one the reads simply
    aren't logged.

    Never raises: a tool that errors out or returns nothing makes that id
    unreadable, which :meth:`CoderTaskContext.run_result` reports.
    """
    reads = []
    for element_id in task.element_ids:
        if call_log is None:
            payload = _call(read_element, element_id)
        else:
            with call_log.tool_call(READ_TOOL, {"element_id": element_id}) as call:
                if call.refused:
                    # Budget spent (COM-157): the id stays unread, and the
                    # run says so rather than guessing at the element.
                    payload = {"error": call.refused}
                else:
                    payload = _call(read_element, element_id)
                    call.ok = isinstance(payload, Mapping) and not payload.get("error")
        reads.append(_as_read(element_id, payload))
    return CoderTaskContext(task=task, reads=tuple(reads))


def _call(read_element: Callable[[str], Any], element_id: str) -> Any:
    """``read_element(element_id)``, with a failure turned into an error payload."""
    try:
        return read_element(element_id)
    except Exception as exc:  # the id is unreadable — that is the answer
        return {"error": f"{type(exc).__name__}: {exc}"}
