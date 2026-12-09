"""COM-077: the run's evidence, read out of the run log and nothing else.

``task_done(status="ok")`` is a claim, not a fact. Before anything decides
whether a task is ``done`` or ``partial``, the run has to be reduced to what
it demonstrably *did* — and the only admissible source for that is the run
log itself (``logs/llm-runs/<role>/<run_id>.jsonl``, written line by line by
:mod:`src.llm.llm_run_recorder`): the tool calls the run really made, the
hashes of the files it really touched, the exit codes the shell really
returned, the stop records the run really ended on. The agent's own final
text is never read here; it is the thing that will be checked *against* this
package, so letting it in would make the check circular.

:func:`collect_evidence` turns a run log into one :class:`EvidencePackage`:

``files``
    One :class:`FileEvidence` per path the log carries hashes for, with the
    first ``hash_before`` and the last ``hash_after`` seen — a file whose two
    hashes are equal is present but *not* in
    :attr:`EvidencePackage.changed_files`, because an edit that changed no
    bytes changed nothing.

``commands``
    One :class:`CommandEvidence` per shell call, carrying its exit code, the
    paths named on its command line, and its :class:`CommandKind` — tests,
    lint and type check are split out so "the acceptance criterion's test
    command ran and returned 0" and "lint passed over the touched files" are
    answerable without re-parsing anything.

``stop_reasons`` / ``error_max_turns``
    Every ``stopped_*`` token and every ``error_max_turns`` marker found in
    the *structured* fields of the log (``stop_reason``, ``subtype``,
    ``status``, ``error``, ...). Free prose is deliberately not scanned: an
    agent writing "I was not stopped_stall'd" must not be able to invent — or
    erase — a stop record.

``task_done``
    The ``task_done`` calls with the status each one claimed, kept so the
    claim can be compared with the rest of the package. Their presence is
    recorded, never credited.

Exit codes come only from the log's own ``exit_code``/``returncode`` fields.
A tool's ``ok`` flag does not establish the shell command's return code.

Pure and total: it reads records, allocates no processes, touches no journal,
and never raises on a malformed log — an unparseable line is counted in
:attr:`EvidencePackage.records_skipped` instead of aborting the collection. A
run log that does not exist yields an empty package, which is the honest
answer: no log, no evidence, nothing to credit.




"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping
from enum import StrEnum
from os import PathLike
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.tracing import implements, implements_module

implements_module("COM-077", "COM-076", "REQ-010")


__all__ = [
    "DONE_STATUSES",
    "ERROR_MAX_TURNS",
    "FILE_TOOLS",
    "SHELL_TOOLS",
    "TASK_DONE_TOOL",
    "CommandEvidence",
    "CommandKind",
    "EvidencePackage",
    "FileEvidence",
    "TaskDoneCall",
    "classify_command",
    "collect_evidence",
    "command_paths",
    "parse_run_log",
]

#: Tool names (after :func:`_tool_name` normalisation) whose calls are shell
#: commands — the only records an exit code is ever read from.
SHELL_TOOLS: frozenset[str] = frozenset({"bash", "shell", "run_command"})

#: Tool names whose calls write files. A record of one of these carrying a
#: path and a hash is file evidence; carrying no hash it is no evidence.
FILE_TOOLS: frozenset[str] = frozenset(
    {"edit", "write", "multiedit", "notebookedit", "apply_patch"}
)

#: The self-report call itself. Recorded, compared, never believed.
TASK_DONE_TOOL = "task_done"

#: ``status`` values of a ``task_done`` call that claim the work is finished.
DONE_STATUSES: frozenset[str] = frozenset({"ok", "done", "success", "completed"})

#: The out-of-turns marker COM-077 names explicitly.
ERROR_MAX_TURNS = "error_max_turns"

#: Any ``stopped_*`` token: ``stopped_stall``, ``stopped_repeat``, and
#: whatever a future stop reason is called — the requirement says
#: ``stopped_*``, so the pattern does too.
_STOPPED_RE = re.compile(r"\bstopped_[a-z0-9_]+\b")
_EMERGENCY_TERMINATIONS = frozenset(
    {
        "timeout",
        "timed_out",
        "cancelled",
        "canceled",
        "aborted",
        "interrupted",
        "killed",
        "provider_error",
    }
)

#: The record fields a stop marker is looked for in. Structured fields only.
_STOP_FIELDS: tuple[str, ...] = (
    "stop_reason",
    "stopReason",
    "subtype",
    "status",
    "error",
    "reason",
    "outcome",
)

#: Nested payloads whose own structured fields are scanned as well.
_NESTED_FIELDS: tuple[str, ...] = ("result", "extra", "response")

#: Where a shell record's exit code may be written, in the order tried.
_EXIT_CODE_FIELDS: tuple[str, ...] = (
    "exit_code",
    "exitCode",
    "returncode",
    "return_code",
)

#: Where a shell record's command text may be written.
_COMMAND_FIELDS: tuple[str, ...] = ("command", "cmd", "script")

#: Where a file record's path may be written.
_PATH_FIELDS: tuple[str, ...] = ("file_path", "path", "notebook_path", "filename")


class CommandKind(StrEnum):
    """What a shell call was: the three kinds COM-077 judges by, plus rest."""

    TEST = "test"
    TYPECHECK = "typecheck"
    LINT = "lint"
    FORMAT = "format"
    OTHER = "other"


#: Substrings that name a test run. Matched against the lowercased command,
#: in :data:`_KIND_MARKERS` order, so ``ruff check . && pytest`` is a test
#: run (its raw text is kept, so nothing about it is lost).
_KIND_MARKERS: tuple[tuple[CommandKind, tuple[str, ...]], ...] = (
    (
        CommandKind.TEST,
        (
            "pytest",
            "py.test",
            "unittest",
            "make test",
            "npm test",
            "npm run test",
            "yarn test",
            "pnpm test",
            "jest",
            "vitest",
            "playwright test",
            "go test",
            "cargo test",
            "tox",
        ),
    ),
    (
        CommandKind.FORMAT,
        ("ruff format",),
    ),
    (
        CommandKind.TYPECHECK,
        (
            "mypy",
            "pyright",
            "pyre",
            "tsc",
            "typecheck",
            "type-check",
            "npm run typecheck",
            "npm run type-check",
            "yarn typecheck",
            "pnpm typecheck",
            "make types",
        ),
    ),
    (
        CommandKind.LINT,
        (
            "ruff",
            "flake8",
            "pylint",
            "eslint",
            "prettier",
            "black",
            "make lint",
            "npm run lint",
            "golangci-lint",
            "clippy",
        ),
    ),
)


@implements("COM-077")
def classify_command(command: str) -> CommandKind:
    """Which of the three judged kinds ``command`` is, or ``OTHER``.

    First match in :data:`_KIND_MARKERS` order wins: a compound command that
    both lints and tests counts as the test run, because that is the claim
    the acceptance criteria are written about.


    """
    text = str(command or "").lower()
    for kind, markers in _KIND_MARKERS:
        if any(_calls_command(text, shlex.split(marker)) for marker in markers):
            return kind
    return CommandKind.OTHER


@implements("COM-077")
def command_paths(command: str) -> tuple[str, ...]:
    """The file/directory arguments named on ``command``'s line, in order.

    This is what "lint and type check *over the touched files*" is checked
    against, so it keeps only tokens that look like paths — anything with a
    separator or an extension — and drops flags, operators and the program
    name itself. Deduplicated, order preserved.


    """
    text = str(command or "")
    try:
        tokens = shlex.split(text)
    except ValueError:  # an unbalanced quote is still worth reading
        tokens = text.split()
    found: dict[str, None] = {}
    for token in tokens:
        # ``--cov=src/agents`` names a path as much as a bare argument does,
        # so a flag is read for its value and dropped only when it has none.
        candidate = token.split("=", 1)[1] if "=" in token else token
        if not candidate or candidate.startswith("-"):
            continue
        if candidate in {"&&", "||", "|", ";"}:
            continue
        if "/" in candidate or re.search(r"\.[A-Za-z0-9]+$", candidate):
            found.setdefault(candidate.rstrip("/") or candidate, None)
    return tuple(found)


@implements("COM-077")
class FileEvidence(BaseModel):
    """One path the log carries content hashes for, before and after.

    ``hash_before`` is the first one the log recorded for the path and
    ``hash_after`` the last, so a file edited five times still answers one
    question: is what is on disk now different from what was there when the
    run started.


    """

    model_config = ConfigDict(frozen=True)

    path: str
    hash_before: str | None = None
    hash_after: str | None = None
    #: The tools that touched it, in the order they first did.
    tools: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        """Different logged hashes, including file creation or deletion."""
        return self.hash_before != self.hash_after


@implements("COM-077")
class CommandEvidence(BaseModel):
    """One shell call the log recorded, with the code it came back on."""

    model_config = ConfigDict(frozen=True)

    command: str
    kind: CommandKind = CommandKind.OTHER
    exit_code: int | None = None
    #: The paths named on the command line (:func:`command_paths`).
    files: tuple[str, ...] = ()
    ts: str = ""

    @property
    def passed(self) -> bool:
        """``True`` iff the log says this command returned 0.

        An unknown exit code is never a pass — that is the whole point.
        """
        return self.exit_code == 0


@implements("COM-077")
class TaskDoneCall(BaseModel):
    """One ``task_done`` call: what the run claimed about itself."""

    model_config = ConfigDict(frozen=True)

    status: str = ""
    summary: str = ""
    ts: str = ""

    @property
    def claims_done(self) -> bool:
        """``True`` when the call claimed the task is finished."""
        return self.status.strip().lower() in DONE_STATUSES


@implements("COM-077")
class EvidencePackage(BaseModel):
    """Everything one run can be held to, and nothing it merely said."""

    model_config = ConfigDict(frozen=True)

    run_id: str = ""
    role: str = ""
    task_id: str = ""
    #: Every path the log carried hashes for — changed or not.
    files: tuple[FileEvidence, ...] = ()
    commands: tuple[CommandEvidence, ...] = ()
    #: Every distinct ``stopped_*`` token found, in the order found.
    stop_reasons: tuple[str, ...] = ()
    error_max_turns: bool = False
    task_done: tuple[TaskDoneCall, ...] = ()
    #: How many log records were read, and how many were unreadable.
    records_read: int = 0
    records_skipped: int = 0

    @property
    def changed_files(self) -> tuple[FileEvidence, ...]:
        """The files whose content actually differs after the run."""
        return tuple(evidence for evidence in self.files if evidence.changed)

    @property
    def changed_paths(self) -> tuple[str, ...]:
        """Just the paths of :attr:`changed_files`."""
        return tuple(evidence.path for evidence in self.changed_files)

    @property
    def tests(self) -> tuple[CommandEvidence, ...]:
        return self.commands_of(CommandKind.TEST)

    @property
    def lint_checks(self) -> tuple[CommandEvidence, ...]:
        return self.commands_of(CommandKind.LINT)

    @property
    def typechecks(self) -> tuple[CommandEvidence, ...]:
        return self.commands_of(CommandKind.TYPECHECK)

    @property
    def stopped(self) -> bool:
        """``True`` when the run ended on a stop record of any kind."""
        return bool(self.stop_reasons) or self.error_max_turns

    def commands_of(self, kind: CommandKind) -> tuple[CommandEvidence, ...]:
        """The recorded commands of one kind, in the order they ran."""
        return tuple(command for command in self.commands if command.kind is kind)

    def find_command(self, command: str) -> tuple[CommandEvidence, ...]:
        """Every recorded call of ``command``, in the order they ran.

        The match is on whitespace-normalised text: exactly the command, or a
        command line that contains it (``cd repo && pytest tests/x.py`` is a
        call of ``pytest tests/x.py``). Empty when the acceptance criterion's
        command was never run at all — which is the answer COM-077 turns into
        an unconfirmed claim.
        """
        try:
            wanted = shlex.split(command)
        except ValueError:
            return ()
        if not wanted:
            return ()
        return tuple(
            recorded
            for recorded in self.commands
            if _calls_command(recorded.command, wanted)
        )

    def ran_successfully(self, command: str) -> bool:
        """``True`` iff ``command`` was recorded and returned 0 at least once."""
        return any(recorded.passed for recorded in self.find_command(command))

    def checks_passed(self, kind: CommandKind) -> bool:
        """``True`` iff at least one check of ``kind`` ran and none failed."""
        checks = self.commands_of(kind)
        return bool(checks) and all(check.passed for check in checks)


class _Collector:
    """The mutable half of the parse: records in, one package out."""

    def __init__(self) -> None:
        self.run_id = ""
        self.role = ""
        self.task_id = ""
        self.files: dict[str, dict[str, Any]] = {}
        self.commands: list[CommandEvidence] = []
        self.stop_reasons: dict[str, None] = {}
        self.error_max_turns = False
        self.task_done: list[TaskDoneCall] = []
        self.read = 0
        self.skipped = 0

    def add(self, record: Mapping[str, Any]) -> None:
        """Fold one log record into the package being built."""
        self.read += 1
        self._identity(record)
        self._stop_markers(record)
        tool = _tool_name(record.get("tool"))
        args = _mapping(record.get("args"))
        if tool == TASK_DONE_TOOL:
            self._task_done(record, args)
        if tool in SHELL_TOOLS:
            self._command(record, args)
        self._file(record, args, tool)

    def package(self) -> EvidencePackage:
        return EvidencePackage(
            run_id=self.run_id,
            role=self.role,
            task_id=self.task_id,
            files=tuple(
                FileEvidence(
                    path=path,
                    hash_before=entry["before"],
                    hash_after=entry["after"],
                    tools=tuple(entry["tools"]),
                )
                for path, entry in self.files.items()
            ),
            commands=tuple(self.commands),
            stop_reasons=tuple(self.stop_reasons),
            error_max_turns=self.error_max_turns,
            task_done=tuple(self.task_done),
            records_read=self.read,
            records_skipped=self.skipped,
        )

    # ── One record, field by field ──

    def _identity(self, record: Mapping[str, Any]) -> None:
        """First non-empty ``run_id``/``role``/``task_id`` wins."""
        self.run_id = self.run_id or _text(record.get("run_id"))
        self.role = self.role or _text(record.get("role"))
        self.task_id = self.task_id or _text(record.get("task_id"))

    def _stop_markers(self, record: Mapping[str, Any]) -> None:
        """Collect ``stopped_*`` / ``error_max_turns`` from structured fields."""
        if record.get(ERROR_MAX_TURNS) is True:
            self.error_max_turns = True
        for payload in _stop_payloads(record):
            if payload.get(ERROR_MAX_TURNS) is True:
                self.error_max_turns = True
            for field in _STOP_FIELDS:
                value = payload.get(field)
                if value is None or isinstance(value, bool | Mapping | list):
                    continue
                text = str(value)
                if ERROR_MAX_TURNS in text:
                    self.error_max_turns = True
                for token in _STOPPED_RE.findall(text):
                    self.stop_reasons.setdefault(token, None)
                if text in _EMERGENCY_TERMINATIONS and (
                    field == "stop_reason" or record.get("kind") == "model"
                ):
                    self.stop_reasons.setdefault(text, None)

    def _task_done(self, record: Mapping[str, Any], args: Mapping[str, Any]) -> None:
        self.task_done.append(
            TaskDoneCall(
                status=_text(args.get("status") or args.get("state")),
                summary=_text(
                    args.get("summary") or args.get("text") or args.get("message")
                ),
                ts=_text(record.get("ts")),
            )
        )

    def _command(self, record: Mapping[str, Any], args: Mapping[str, Any]) -> None:
        command = _first_text(_COMMAND_FIELDS, args, record)
        if not command:
            return
        exit_code = _exit_code(record)
        self.commands.append(
            CommandEvidence(
                command=command,
                kind=classify_command(command),
                exit_code=exit_code,
                files=command_paths(command),
                ts=_text(record.get("ts")),
            )
        )

    def _file(
        self, record: Mapping[str, Any], args: Mapping[str, Any], tool: str
    ) -> None:
        """Merge one record's file hashes into the per-path evidence."""
        if tool == TASK_DONE_TOOL:
            return
        path = _first_text(_PATH_FIELDS, args, record)
        if not path:
            return
        before, after = _hashes(record, args)
        after_recorded = any(
            field in payload
            for payload in (record, args)
            for field in ("hash_after", "after_hash")
        ) or "after" in (_mapping(record.get("hashes")) or _mapping(args.get("hashes")))
        if not after_recorded:
            return
        if before is None and after is None:
            return  # a path without hashes proves nothing about its content
        entry = self.files.setdefault(
            path, {"before": before, "after": None, "tools": []}
        )
        entry["after"] = after
        label = tool or _tool_name(record.get("kind"))
        if label and label not in entry["tools"]:
            entry["tools"].append(label)


@implements("COM-077")
def parse_run_log(source: str | Iterable[str | Mapping[str, Any]]) -> EvidencePackage:
    """The evidence in one run log, given as JSONL text or as records.

    Accepts what the caller happens to hold: the file's text, an iterable of
    lines, or the decoded records themselves. A line that is not a JSON object
    is skipped and counted — a corrupt log yields less evidence, never an
    exception.


    """
    collector = _Collector()
    for item in source.splitlines() if isinstance(source, str) else source:
        if isinstance(item, Mapping):
            collector.add(item)
            continue
        line = str(item).strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except (TypeError, ValueError):
            collector.skipped += 1
            continue
        if isinstance(record, Mapping):
            collector.add(record)
        else:
            collector.skipped += 1
    return collector.package()


@implements("COM-077")
def collect_evidence(
    source: str | PathLike[str] | Iterable[str | Mapping[str, Any]],
) -> EvidencePackage:
    """The evidence package of a run log, by path or by content.

    A :class:`~pathlib.Path` (or any ``PathLike``) is read as JSONL; anything
    else goes straight to :func:`parse_run_log`. A path that does not exist
    gives an empty package rather than an error: a run that left no log left
    no evidence, and an empty package is exactly what COM-077 refuses to call
    ``done``.


    """
    if isinstance(source, PathLike):
        path = Path(source)
        if not path.is_file():
            return EvidencePackage()
        return parse_run_log(path.read_text(encoding="utf-8", errors="replace"))
    return parse_run_log(source)


# ── Field readers ──


@implements("COM-076")
def _calls_command(command: str, wanted: list[str]) -> bool:
    """Match an invoked command, never an echo or a similarly prefixed path."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    for index in range(len(tokens)):
        if index and tokens[index - 1] not in {"&&", "||", ";", "|", "(", "&"}:
            continue
        invocation = tokens[index:]
        while invocation:
            if invocation[: len(wanted)] == wanted:
                return True
            if invocation[:2] == ["uv", "run"] or (
                len(invocation) >= 2
                and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(invocation[0]).name)
                and invocation[1] == "-m"
            ):
                invocation = invocation[2:]
            elif invocation[0] == "npx":
                invocation = invocation[1:]
            else:
                break
    return False


def _tool_name(value: Any) -> str:
    """``mcp__spec-editor__task_done`` → ``task_done``; lowercased."""
    name = str(value or "").strip().lower()
    return name.rpartition("__")[2] if "__" in name else name


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _first_text(fields: Iterable[str], *payloads: Mapping[str, Any]) -> str:
    """First non-empty string value of ``fields`` across ``payloads``."""
    for payload in payloads:
        for field in fields:
            text = _text(payload.get(field))
            if text:
                return text
    return ""


def _hashes(
    record: Mapping[str, Any], args: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    """A record's before/after content hashes, flat or under ``hashes``."""
    nested = _mapping(record.get("hashes")) or _mapping(args.get("hashes"))
    before = (
        _first_text(("hash_before", "before_hash"), args, record)
        or _text(nested.get("before"))
        or None
    )
    after = (
        _first_text(("hash_after", "after_hash"), args, record)
        or _text(nested.get("after"))
        or None
    )
    return before, after


@implements("COM-076", "REQ-010")
def _exit_code(record: Mapping[str, Any]) -> int | None:
    """Read an actual return code; tool success and input arguments prove none."""
    result = _mapping(record.get("result"))
    for payload in (record, result):
        for field in _EXIT_CODE_FIELDS:
            value = payload.get(field)
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, int) or (
                isinstance(value, str) and re.fullmatch(r"-?\d+", value)
            ):
                return int(value)
    return None


def _stop_payloads(record: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """The record itself plus the nested payloads worth scanning."""
    payloads = [record]
    for field in _NESTED_FIELDS:
        nested = record.get(field)
        if isinstance(nested, Mapping):
            payloads.append(nested)
    return tuple(payloads)
